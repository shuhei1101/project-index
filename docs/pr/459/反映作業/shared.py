"""反映作業のスクリプトが共有する、索引のサーバーの状態・クローンとリモートの commit の取得と、待ちの上限・再試行。"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

# スクリプトを叩くブランチのリポジトリの直下
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))

import restart_check  # noqa: E402

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# 再起動の前の状態の記録（実行が記載し、確認が参照する）
BEFORE_FILE = Path("/tmp/project-index-pr459-before.json")  # noqa: S108
# この作業 PR が変更したファイルと追加した判定（commit がマージした変更を含むかの判定に使用する）
CHANGED_FILE = "src/project_index/features/write/rename_referrers.py"
ADDED_CODE = "source.table(document.kind).sqlite is not None"
# スクリプトの全体の待ちの上限。起動する側のコマンドの待ちの上限 300 秒から、安全率 20% を引く
TOTAL_SEC = 240
# git の 1 回の上限。最も重い ls-remote の実測の最大 1.83 秒の 10 倍（PR #422 の 3 回計測）を切り上げる
GIT_TIMEOUT_SEC = 20
# tools/list の 1 回の上限。同じサーバーの status の上限（40 秒）に合わせる
TOOLS_LIST_TIMEOUT_SEC = 40
# 1 回目を含む試行の回数と、指数バックオフの基準。status 3 回（40 秒ずつ）と待ち最大 6 秒が全体の上限に収まる
ATTEMPTS = 3
BACKOFF_BASE_SEC = 2
SERVER_ERROR = 500

_deadline = time.monotonic() + TOTAL_SEC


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
    return isinstance(error, (OSError, subprocess.SubprocessError))


def retry[T](action: Callable[[], T]) -> T:
    """読み取りの一時的な失敗を上限つきで再試行する。"""
    for attempt in range(1, ATTEMPTS):
        try:
            return action()
        except Exception as error:
            if not _is_transient(error):
                raise
            time.sleep(within(random.uniform(0, BACKOFF_BASE_SEC * 2 ** (attempt - 1))))  # noqa: S311
    return action()


def _request(method: str, params: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    """管理の MCP のメソッドを 1 回呼び、結果を返却する。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    request = urllib.request.Request(
        ADMIN_MCP,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(request, timeout=within(timeout)) as response:  # noqa: S310
        raw = response.read().decode()
    # 応答がイベントの形式なら、`data:` の行が本文
    lines = [line[6:] for line in raw.splitlines() if line.startswith("data: ")]
    return json.loads(lines[0] if lines else raw)["result"]


def call_tool(name: str, *, timeout: float) -> dict[str, Any]:
    """引数の無い管理の MCP のツールを 1 回呼び、結果を返却する。"""
    return _request("tools/call", {"name": name, "arguments": {}}, timeout=timeout)


def tool_schemas() -> dict[str, dict[str, Any]]:
    """稼働中の管理の MCP のツールの名前 → `inputSchema` を 1 回取得する。"""
    result = _request("tools/list", {}, timeout=TOOLS_LIST_TIMEOUT_SEC)
    return {tool["name"]: tool["inputSchema"] for tool in result["tools"]}


def argument_problems(
    schemas: dict[str, dict[str, Any]], name: str, arguments: dict[str, Any]
) -> list[str]:
    """ツールに指定する引数が、稼働中のサーバーの `inputSchema` に一致しない箇所を返却する。"""
    # import できない環境では、呼び出し側が照合の失敗として扱う
    import jsonschema

    schema = schemas.get(name)
    if schema is None:
        return ["ツールが無い"]
    validator = jsonschema.Draft202012Validator(schema)
    problems = [error.message for error in validator.iter_errors(arguments)]
    # `additionalProperties` の指定が無いスキーマでも、知らない名前の引数を不一致にする
    if "additionalProperties" not in schema:
        known = schema.get("properties", {})
        problems.extend(f"知らない引数: {key}" for key in arguments if key not in known)
    return problems


def status() -> dict[str, Any]:
    """索引のサーバーの状態を 1 回取得する。"""
    return restart_check.fetch_status()


def _git(*args: str) -> str:
    """クローンで git を 1 回実行し、標準出力を返却する。"""
    return subprocess.run(
        ["git", "-C", CLONE, *args],
        capture_output=True,
        text=True,
        timeout=within(GIT_TIMEOUT_SEC),
        check=True,
    ).stdout.strip()


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return _git("rev-parse", "HEAD")


def remote_head() -> str:
    """リモートの develop の commit を取得する。"""
    return _git("ls-remote", "origin", "refs/heads/develop").split()[0]


def has_change(commit: str) -> bool:
    """commit のコードが、この作業 PR の変更を含むかを返却する。"""
    return ADDED_CODE in _git("show", f"{commit}:{CHANGED_FILE}")
