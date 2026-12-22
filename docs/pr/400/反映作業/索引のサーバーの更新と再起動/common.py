"""索引のサーバーの状態とクローンの commit を読む共通の処理。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# git の 1 回の上限。最も重い ls-remote の実測の最大 1.83 秒の 10 倍（3 回計測）を切り上げる
GIT_TIMEOUT_SEC = 20


def status() -> dict[str, Any]:
    """索引のサーバーの状態を 1 回取得する。"""
    arguments: dict[str, object] = {"format": "json"}
    result = shared.call_tool(ADMIN_MCP, "status", arguments, timeout=shared.READ_TIMEOUT_SEC)
    return result["structuredContent"]


def _git(*args: str) -> str:
    """クローンで git を 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        ["git", "-C", CLONE, *args],
        capture_output=True,
        text=True,
        timeout=shared.within(GIT_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode != 0:
        msg = f"git -C {CLONE} {' '.join(args)}: {result.stderr.strip()}"
        raise shared.TransientError(msg)
    return result.stdout.strip()


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return _git("rev-parse", "HEAD")


def remote_head() -> str:
    """リモートの develop の commit を 1 回取得する。"""
    return _git("ls-remote", "origin", "refs/heads/develop").split()[0]
