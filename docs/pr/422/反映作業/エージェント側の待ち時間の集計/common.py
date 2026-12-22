"""エージェントの会話の記録からの、文書の MCP のツールごとの待ち時間の集計（この作業のスクリプトの共通の処理）。"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# この作業 PR で追加するファイル。稼働中の commit にあれば、マージした変更を含む
NEW_FILE = "src/project_index/features/documents/parse_store.py"
# 変更後のサーバーが、初めての起動で作成するファイル。サーバーのログは数時間で入れ替わり、起動の行が残らない
STORE = Path("/home/shuhei2441/.local/state/project-index/parse-store.sqlite3")
HOME = Path("/home/shuhei2441")
TRANSCRIPTS = ".claude*/projects/**/*.jsonl"
PREFIX = "mcp__plugin_project-index_project-index__"
GIT_TIMEOUT_SEC = 20
# 90 パーセンタイルの目標値（NFR-1）の秒数と、判定に使用する最小の件数
TARGETS = {"search_docs": (3.0, 300), "write_docs": (10.0, 50)}
# Issue #413 の本文にある、変更前の（中央値, 90 パーセンタイル）
BEFORE = {
    "search_docs": (1.1, 21.2),
    "write_docs": (5.4, 41.6),
    "trace_related": (2.6, 46.8),
    "list_changes": (18.0, 57.2),
}
KINDS = (("loading", "WorktreeLoadingError"), ("timeout", "The operation timed out"))


@dataclass
class ToolSummary:
    """1 つのツールの待ち時間と、エラーの件数。"""

    seconds: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=lambda: dict.fromkeys(dict(KINDS), 0))

    def percentile(self, ratio: float) -> float:
        """待ち時間のパーセンタイルを返却する。"""
        ordered = sorted(self.seconds)
        return ordered[max(0, math.ceil(len(ordered) * ratio) - 1)]


def running_commit() -> str:
    """稼働中の索引のサーバーが起動した commit を返却する。"""
    return str(shared.status()["commit"])


def includes_change(commit: str) -> bool:
    """稼働中のコードが、この作業 PR の変更を含むか。"""
    listed = subprocess.run(
        ["git", "-C", CLONE, "ls-tree", "--name-only", commit, "--", NEW_FILE],
        capture_output=True,
        text=True,
        timeout=shared.within(GIT_TIMEOUT_SEC),
        check=True,
    )
    return listed.stdout.strip() == NEW_FILE


def started_at() -> datetime:
    """マージした変更を含むサーバーが初めて起動した時刻を、保存先のファイルの作成時刻から返却する。"""
    # `st_birthtime` は Linux の Python に無いため、stat のコマンドで取得する
    result = subprocess.run(
        ["stat", "-c", "%W", str(STORE)],
        capture_output=True,
        text=True,
        timeout=shared.within(GIT_TIMEOUT_SEC),
        check=False,
    )
    # 作成時刻を持たないファイルシステムは 0 を返却する
    if result.returncode != 0 or int(result.stdout) <= 0:
        msg = f"stat -c %W {STORE}: {result.stdout.strip()} {result.stderr.strip()}"
        raise RuntimeError(msg)
    return datetime.fromtimestamp(int(result.stdout), UTC)


def transcripts(since: datetime) -> list[Path]:
    """`since` の後に書き込まれた会話の記録を、実体の重なりを除いて返却する。"""
    paths = {path.resolve() for path in HOME.glob(TRANSCRIPTS)}
    return sorted(path for path in paths if path.stat().st_mtime >= since.timestamp())


def summarize(since: datetime, until: datetime | None = None) -> dict[str, ToolSummary]:
    """期間の中の呼び出しから結果の返却までの時間を、ツールごとに集計する。"""
    until = until or datetime.now(UTC)
    summaries: dict[str, ToolSummary] = {}
    # 引き継いだ会話の記録には同じ呼び出しが重なるため、呼び出しの ID ごとに 1 回のみ数える
    seen: set[str] = set()
    for path in transcripts(since):
        calls: dict[str, tuple[str, datetime]] = {}
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if PREFIX not in line and '"tool_result"' not in line:
                    continue
                _read_line(line, calls, seen, summaries, (since, until))
    return summaries


def _read_line(
    line: str,
    calls: dict[str, tuple[str, datetime]],
    seen: set[str],
    summaries: dict[str, ToolSummary],
    period: tuple[datetime, datetime],
) -> None:
    """会話の記録の 1 行から、呼び出しを記録するか、結果までの時間を集計に加える。"""
    try:
        entry = json.loads(line)
        content = entry["message"]["content"]
        at = datetime.fromisoformat(entry["timestamp"])
    except ValueError, KeyError, TypeError:
        # 書き込みの途中の行と、発言でない行
        return
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and str(block.get("name")).startswith(PREFIX):
            calls[block["id"]] = (block["name"].removeprefix(PREFIX), at)
        elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
            call_id = block["tool_use_id"]
            name, called = calls.pop(call_id)
            if call_id in seen or not period[0] <= called <= period[1]:
                continue
            seen.add(call_id)
            summary = summaries.setdefault(name, ToolSummary())
            summary.seconds.append((at - called).total_seconds())
            if block.get("is_error"):
                text = json.dumps(block.get("content"), ensure_ascii=False)
                for kind, word in KINDS:
                    summary.errors[kind] += word in text


def print_summary(summaries: dict[str, ToolSummary]) -> None:
    """集計を、変更前の値と並べて出す。"""
    for name, item in sorted(summaries.items(), key=lambda pair: -len(pair[1].seconds)):
        before = BEFORE.get(name)
        compared = f"（変更前は {before[0]}・{before[1]}）" if before else ""
        print(
            f"{name}: 件数 {len(item.seconds)}・中央値 {item.percentile(0.5):.1f} 秒・"
            f"90 パーセンタイル {item.percentile(0.9):.1f} 秒{compared}・"
            f"WorktreeLoadingError {item.errors['loading']} 件・時間切れ {item.errors['timeout']} 件"
        )


def shortages(summaries: dict[str, ToolSummary]) -> list[str]:
    """判定に要る件数に足りないツールを、足りない件数と一緒に返却する。"""
    counts = {name: len(summaries[name].seconds) if name in summaries else 0 for name in TARGETS}
    return [
        f"{name} {counts[name]}/{least} 件"
        for name, (_, least) in TARGETS.items()
        if counts[name] < least
    ]


def violations(summaries: dict[str, ToolSummary]) -> list[str]:
    """目標値を超えたツールと、残っているエラーを返却する。"""
    found = [
        f"{name} の 90 パーセンタイルが {summaries[name].percentile(0.9):.1f} 秒（目標値 {limit:g} 秒）"
        for name, (limit, _) in TARGETS.items()
        if name in summaries and summaries[name].percentile(0.9) > limit
    ]
    loading = sum(item.errors["loading"] for item in summaries.values())
    return [*found, f"WorktreeLoadingError が {loading} 件"] if loading else found
