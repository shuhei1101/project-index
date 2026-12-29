"""索引のサーバーの管理の MCP と、クローンの git の呼び出し（この作業のスクリプトの共通の処理）。"""

import json
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# 修正を取り込んだ commit のみが持つファイル
FIXED_FILE = "src/project_index/features/post_write/judge_pool.py"
# 負荷平均 50 の端末で status が 25 秒を超えることがあったため、1 回を 40 秒で打ち切り、5 回まで取り直す
# （合計 40 × 5 + 5 × 4 = 220 秒。コマンドの待ちの上限 300 秒に収まる）
STATUS_TIMEOUT_SEC = 40
STATUS_ATTEMPTS = 5
STATUS_INTERVAL_SEC = 5


def call_admin(name: str, arguments: dict[str, object], timeout: int) -> dict[str, Any]:
    """管理の MCP のツールを 1 回呼び、結果を返す。"""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    request = urllib.request.Request(
        ADMIN_MCP,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return json.load(response)["result"]


def read_status() -> dict[str, Any]:
    """status を、通信の失敗のときに上限つきで取り直して返す（読み取りのみ）。"""
    for attempt in range(1, STATUS_ATTEMPTS + 1):
        try:
            result = call_admin("status", {"format": "json"}, STATUS_TIMEOUT_SEC)
        except urllib.error.URLError, TimeoutError, ConnectionError:
            if attempt == STATUS_ATTEMPTS:
                raise
            time.sleep(STATUS_INTERVAL_SEC)
        else:
            return result["structuredContent"]
    raise AssertionError


def git(*args: str) -> str:
    """クローンで git を実行し、標準出力を返す。"""
    completed = subprocess.run(
        ["git", "-C", CLONE, *args], capture_output=True, text=True, timeout=60, check=True
    )
    return completed.stdout.strip()


def has_fix(commit: str) -> bool:
    """commit が修正を含むか。"""
    return git("ls-tree", "--name-only", commit, "--", FIXED_FILE) == FIXED_FILE
