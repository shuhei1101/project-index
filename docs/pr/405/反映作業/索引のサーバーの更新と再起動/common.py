"""反映作業のスクリプトが共有する、待ちの上限・再試行・索引のサーバーの呼び出し。"""

from __future__ import annotations

import http.client
import json
import random
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

# スクリプトの全体の待ちの上限。起動する側のコマンドの待ちの上限 300 秒から、安全率 20% を引く
TOTAL_SEC = 240
# 読み取りの HTTP の上限。最も重い検索の実測の最大 0.9 秒の 10 倍を切り上げる
READ_TIMEOUT_SEC = 10
# git の 1 回の上限。最も重い ls-remote の実測の最大 1.83 秒の 10 倍を切り上げる
GIT_TIMEOUT_SEC = 20
# 1 回目を含む試行の回数と、指数バックオフの基準
ATTEMPTS = 3
BACKOFF_BASE_SEC = 2
SERVER_ERROR = 500

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
LOG_FILE = Path("/home/shuhei2441/.local/state/project-index/logs/project-index.log")
RECORD_PREFIX = "稼働中の記録（"
# 60 秒ごとの記録を含む末尾の量（1 分の要求の記録は 1 MB に満たない）
LOG_TAIL_BYTES = 4 * 1024 * 1024

_deadline = time.monotonic() + TOTAL_SEC


class TransientError(Exception):
    """再試行で回復し得る失敗。"""


def within(timeout: float) -> float:
    """1 回の待ちの上限を、全体の残り時間に収める。"""
    left = _deadline - time.monotonic()
    if left <= 0:
        msg = f"スクリプトの全体の待ちの上限 {TOTAL_SEC} 秒を超えた"
        raise RuntimeError(msg)
    return min(timeout, left)


def _is_transient(error: Exception) -> bool:
    """接続の失敗・タイムアウト・HTTP 5xx か。"""
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= SERVER_ERROR
    return isinstance(
        error,
        (
            TransientError,
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            subprocess.TimeoutExpired,
        ),
    )


def retry[T](action: Callable[[], T]) -> T:
    """読み取りの一時的な失敗を、指数バックオフとジッターで上限つきで再試行する。"""
    for attempt in range(1, ATTEMPTS):
        try:
            return action()
        except Exception as error:
            if not _is_transient(error):
                raise
            time.sleep(random.uniform(0, BACKOFF_BASE_SEC * 2 ** (attempt - 1)))  # noqa: S311
    return action()


def _post(url: str, body: dict[str, object], *, timeout: float) -> str:
    """JSON の本文を 1 回送信し、応答の本文を返却する。"""
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(request, timeout=within(timeout)) as response:  # noqa: S310
        return response.read().decode()


def call_tool(
    url: str, name: str, arguments: dict[str, object], *, timeout: float
) -> dict[str, Any]:
    """セッションを持たない MCP のツールを 1 回呼び、結果を返却する。"""
    params: dict[str, object] = {"name": name, "arguments": arguments}
    body: dict[str, object] = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    raw = _post(url, body, timeout=timeout)
    event = re.search(r"^data: (.*)$", raw, re.MULTILINE)
    return json.loads(event.group(1) if event else raw)["result"]


def status() -> dict[str, Any]:
    """索引のサーバーの状態を 1 回取得する。"""
    return call_tool(ADMIN_MCP, "status", {"format": "json"}, timeout=READ_TIMEOUT_SEC)[
        "structuredContent"
    ]


def last_runtime_record() -> dict[str, Any] | None:
    """サーバーのログの末尾から、最後の稼働中の記録を取り出す（無ければ `None`）。"""
    size = LOG_FILE.stat().st_size
    with LOG_FILE.open("rb") as log:
        log.seek(max(0, size - LOG_TAIL_BYTES))
        lines = log.read().decode(errors="replace").splitlines()
    for line in reversed(lines):
        if RECORD_PREFIX not in line:
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            # 読み始めの位置で途中から始まる行
            continue
    return None


def _git(*args: str) -> str:
    """クローンで git を 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        ["git", "-C", CLONE, *args],
        capture_output=True,
        text=True,
        timeout=within(GIT_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode != 0:
        msg = f"git -C {CLONE} {' '.join(args)}: {result.stderr.strip()}"
        raise TransientError(msg)
    return result.stdout.strip()


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return _git("rev-parse", "HEAD")


def remote_head() -> str:
    """リモートの develop の commit を 1 回取得する。"""
    return _git("ls-remote", "origin", "refs/heads/develop").split()[0]
