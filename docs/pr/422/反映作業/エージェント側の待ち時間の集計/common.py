"""エージェントの会話の記録からの、文書の MCP のツールごとの待ち時間の集計（この作業のスクリプトの共通の処理）。"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
# 集計する期間の上限。会話の記録は 1 日に約 2.4 GB 増え、1 GB の集計に約 13 秒かかる。
# コマンドの待ちの上限 300 秒に、負荷の高い端末でも収まる長さにする
PERIOD = timedelta(hours=48)
# 要件の例外「保存した結果が無い最初の 1 回」とみなす、初めての起動からの時間。
# 全配信元の読み込みの実測の最大 60 秒に、裏の検査の分として 5 倍の余裕を持たせる
FIRST_LOAD = timedelta(minutes=5)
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


@dataclass(frozen=True)
class Call:
    """1 回の呼び出しのツールの名前・時刻・引数。"""

    name: str
    at: datetime
    arguments: dict[str, object]


@dataclass
class ToolSummary:
    """1 つのツールの待ち時間と、エラーの件数。"""

    seconds: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=lambda: dict.fromkeys(dict(KINDS), 0))
    # `WorktreeLoadingError` になった呼び出し
    loading: list[Call] = field(default_factory=list)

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


def transcripts(since: datetime, until: datetime | None = None) -> list[Path]:
    """`since` の後に書き込まれ、`until` までに始まった会話の記録を、実体の重なりを除いて返却する。"""
    paths = {path.resolve() for path in HOME.glob(TRANSCRIPTS)}
    recent = sorted(path for path in paths if path.stat().st_mtime >= since.timestamp())
    return [path for path in recent if until is None or _starts_by(path, until)]


def _starts_by(path: Path, until: datetime) -> bool:
    """会話の記録の最初の時刻が `until` 以前か（時刻を持つ行が無ければ、発言が無いため対象にしない）。"""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                return datetime.fromisoformat(json.loads(line)["timestamp"]) <= until
            except ValueError, KeyError, TypeError:
                # 時刻を持たない行
                continue
    return False


def summarize(since: datetime) -> dict[str, ToolSummary]:
    """期間の中の呼び出しから結果の返却までの時間を、ツールごとに集計する。"""
    until = min(since + PERIOD, datetime.now(UTC))
    summaries: dict[str, ToolSummary] = {}
    # 引き継いだ会話の記録には同じ呼び出しが重なるため、呼び出しの ID ごとに 1 回のみ数える
    seen: set[str] = set()
    for path in transcripts(since, until):
        calls: dict[str, Call] = {}
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if PREFIX not in line and '"tool_result"' not in line:
                    continue
                _read_line(line, calls, seen, summaries, (since, until))
    return summaries


def _read_line(
    line: str,
    calls: dict[str, Call],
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
            calls[block["id"]] = Call(
                block["name"].removeprefix(PREFIX), at, block.get("input") or {}
            )
        elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
            call_id = block["tool_use_id"]
            call = calls.pop(call_id)
            if call_id in seen or not period[0] <= call.at <= period[1]:
                continue
            seen.add(call_id)
            summary = summaries.setdefault(call.name, ToolSummary())
            summary.seconds.append((at - call.at).total_seconds())
            if block.get("is_error"):
                text = json.dumps(block.get("content"), ensure_ascii=False)
                for kind, word in KINDS:
                    summary.errors[kind] += word in text
                if KINDS[0][1] in text:
                    summary.loading.append(call)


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


def loading_calls(summaries: dict[str, ToolSummary]) -> list[Call]:
    """`WorktreeLoadingError` になった呼び出しを、時刻の順に返却する。"""
    return sorted(
        (call for item in summaries.values() for call in item.loading), key=lambda call: call.at
    )


def is_first_load(call: Call, since: datetime) -> bool:
    """要件が例外とする、保存した結果が無い最初の 1 回の間の呼び出しか。"""
    return call.at <= since + FIRST_LOAD


def print_loading(summaries: dict[str, ToolSummary], since: datetime) -> None:
    """`WorktreeLoadingError` の時刻・集計の始まりからの経過・配信元・ワークツリーを 1 行ずつ出す。"""
    for call in loading_calls(summaries):
        minutes = (call.at - since).total_seconds() / 60
        note = "・最初の 1 回の例外" if is_first_load(call, since) else ""
        print(
            f"WorktreeLoadingError: {call.at.astimezone():%Y-%m-%d %H:%M:%S}"
            f"（始まりから {minutes:.1f} 分{note}）{call.name}"
            f" source={call.arguments.get('source')} worktree={call.arguments.get('worktree')}"
        )


def shortages(summaries: dict[str, ToolSummary]) -> list[str]:
    """判定に要る件数に足りないツールを、足りない件数と一緒に返却する。"""
    counts = {name: len(summaries[name].seconds) if name in summaries else 0 for name in TARGETS}
    return [
        f"{name} {counts[name]}/{least} 件"
        for name, (_, least) in TARGETS.items()
        if counts[name] < least
    ]


def violations(summaries: dict[str, ToolSummary], since: datetime) -> list[str]:
    """目標値を超えたツールと、要件の例外に当たらないエラーを返却する。"""
    found = [
        f"{name} の 90 パーセンタイルが {summaries[name].percentile(0.9):.1f} 秒（目標値 {limit:g} 秒）"
        for name, (limit, _) in TARGETS.items()
        if name in summaries and summaries[name].percentile(0.9) > limit
    ]
    loading = [call for call in loading_calls(summaries) if not is_first_load(call, since)]
    return [*found, f"WorktreeLoadingError が {len(loading)} 件"] if loading else found
