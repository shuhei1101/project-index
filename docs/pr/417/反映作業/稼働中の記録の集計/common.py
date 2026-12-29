"""稼働中の記録の `post_write` の行の集計（この作業のスクリプトの共通の処理）。"""

import json
import re
import statistics
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# 修正を取り込んだ commit のみが持つファイル
FIXED_FILE = "src/project_index/features/post_write/judge_pool.py"
# 負荷平均 50 の端末で status が 25 秒を超えることがあったため、1 回を 40 秒で打ち切り、5 回まで取り直す
# （合計 40 × 5 + 5 × 4 = 220 秒。コマンドの待ちの上限 300 秒に収まる）
STATUS_TIMEOUT_SEC = 40
STATUS_ATTEMPTS = 5
STATUS_INTERVAL_SEC = 5
LOG_DIR = Path("/home/shuhei2441/.local/state/project-index/logs")
LOG_NAME = "project-index.log"
# アプリの寿命の始まりに 1 回だけ出る行。最後の行を、今のプロセスの起動とみなす
STARTED = "古い会話の記録を削除した"
RECORD = re.compile(
    r"tool=post_write .*slot_wait=(?P<wait>[\d.]+) .*elapsed=(?P<elapsed>[\d.]+) .*outcome=(?P<outcome>\w+)"
)
# 非機能要件『書き込みの後の通知が届かなかった割合』の決定値（%）と、計算に使用する最小の件数
LIMIT_PERCENT = 0.1
MIN_COUNT = 1000
MISSED = ("cancelled", "error")


@dataclass(frozen=True)
class Summary:
    """起動の後の `post_write` の行の集計。"""

    started_at: datetime | None
    until: datetime | None
    count: int
    outcomes: dict[str, int]
    totals: list[float]

    @property
    def missed_percent(self) -> float:
        """通知が届かなかった要求の割合（%）。"""
        missed = sum(self.outcomes.get(name, 0) for name in MISSED)
        return 100 * missed / self.count if self.count else 0.0

    def enough_at(self) -> datetime | None:
        """今の頻度で最小の件数に届く見込みの時刻（頻度を計算できなければ `None`）。"""
        if self.started_at is None or self.until is None or not self.count:
            return None
        per_record = (self.until - self.started_at) / self.count
        return self.until + per_record * (MIN_COUNT - self.count)


def _running_commit() -> str:
    """稼働中の索引のサーバーが起動した commit を返す。"""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "status", "arguments": {"format": "json"}},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    request = urllib.request.Request(ADMIN_MCP, data=json.dumps(body).encode(), headers=headers)
    for attempt in range(1, STATUS_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=STATUS_TIMEOUT_SEC) as response:  # noqa: S310
                return str(json.load(response)["result"]["structuredContent"]["commit"])
        except OSError:
            if attempt == STATUS_ATTEMPTS:
                raise
            time.sleep(STATUS_INTERVAL_SEC)
    raise AssertionError


def check_running() -> bool:
    """稼働中のコードが修正を含むかを確認し、結果の行を出す。

    修正の前のコードは、届かなかった要求も結果を ok と記録するため、集計しても割合にならない。
    """
    try:
        commit = _running_commit()
        listed = subprocess.run(
            ["git", "-C", CLONE, "ls-tree", "--name-only", commit, "--", FIXED_FILE],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, KeyError) as error:
        print("稼働中のコード: failed")
        print(f"POST {ADMIN_MCP} status / git -C {CLONE} ls-tree: {error}")
        return False
    if listed != FIXED_FILE:
        print("稼働中のコード: failed")
        print(f"稼働中の commit {commit} は修正を含まない。先に索引のサーバーを更新して再起動する")
        return False
    print(f"稼働中のコード: ok（{commit}）")
    return True


def summarize() -> Summary:
    """ログを古い順に参照し、最後の起動の後の `post_write` の行を集計する。"""
    files = sorted(LOG_DIR.glob(f"{LOG_NAME}*"), key=lambda path: path.stat().st_mtime)
    started_at: datetime | None = None
    until: datetime | None = None
    outcomes: dict[str, int] = {}
    totals: list[float] = []
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as log:
            for line in log:
                if STARTED not in line and "tool=post_write" not in line:
                    continue
                entry = json.loads(line)
                until = datetime.fromisoformat(entry["ts"])
                # 起動し直した: それまでの行は前のプロセスのもの
                if STARTED in entry["msg"]:
                    started_at, outcomes, totals = until, {}, []
                elif (match := RECORD.search(entry["msg"])) is not None:
                    outcome = match["outcome"]
                    outcomes[outcome] = outcomes.get(outcome, 0) + 1
                    totals.append(float(match["wait"]) + float(match["elapsed"]))
    return Summary(started_at, until, len(totals), outcomes, totals)


def print_summary(summary: Summary) -> None:
    """集計を、変更の前の値と並べて出す。"""
    print(f"対象: {_local(summary.started_at)} の起動の後〜{_local(summary.until)}")
    print(f"件数: {summary.count}（結果の内訳 {summary.outcomes}）")
    if len(summary.totals) > 1:
        cuts = statistics.quantiles(summary.totals, n=1000, method="inclusive")
        print(
            f"待ちと処理の合計: 中央値 {cuts[499]:.2f} 秒・90 パーセンタイル {cuts[899]:.2f} 秒・"
            f"99.9 パーセンタイル {cuts[998]:.2f} 秒（変更の前は 2.13 秒・14.74 秒・145.03 秒）"
        )
    print(
        f"通知が届かなかった割合: {summary.missed_percent:.3f}%（変更の前は 48.2%・目標値は {LIMIT_PERCENT}% 以下）"
    )


def _local(value: datetime | None) -> str:
    """端末の時刻の表記にする。"""
    return "（不明）" if value is None else f"{value.astimezone():%Y-%m-%d %H:%M}"


def shortage(summary: Summary) -> str:
    """件数の不足と、足りる見込みの時刻の説明を返す。"""
    expected = summary.enough_at()
    # 見込みどおりの頻度にならない場合に備え、10 分の余裕を加える
    when = "（計算できない）" if expected is None else _local(expected + timedelta(minutes=10))
    return f"{MIN_COUNT} 件に足りない。{when} 以降に再実行する"
