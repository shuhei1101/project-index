"""索引のサーバーの管理の MCP・文書の MCP を呼ぶ共通の処理。"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from typing import Any

BASE_URL = "http://127.0.0.1:8786"
ADMIN_MCP = f"{BASE_URL}/_admin/mcp/"
DOCS_MCP = f"{BASE_URL}/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
KINDS = ("asset_visual_effect", "asset_audio_effect")
# 検索の作業場所と、1 回で返却させる文書の件数
SEARCH_CWD = "/home/shuhei2441/repo/aituber"
SEARCH_LIMIT = 50
READ_TIMEOUT_SEC = 30
GIT_TIMEOUT_SEC = 60


def call_tool(url: str, name: str, arguments: dict[str, object], timeout: int) -> dict[str, Any]:
    """MCP のツールを 1 回呼び、結果を返却する。"""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return json.load(response)["result"]


def status() -> dict[str, Any]:
    """索引のサーバーの状態を取得する。"""
    return call_tool(ADMIN_MCP, "status", {"format": "json"}, READ_TIMEOUT_SEC)["structuredContent"]


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return subprocess.run(
        ["git", "-C", CLONE, "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SEC,
        check=True,
    ).stdout.strip()


def effect_violations() -> tuple[int, list[str]]:
    """映像・音声のエフェクトを全件検索し、(返却された文書の件数, 違反の行) を返却する。"""
    count = 0
    notes: list[str] = []
    while True:
        result = call_tool(
            DOCS_MCP,
            "search_docs",
            {
                "source": "aituber-assets",
                "cwd": SEARCH_CWD,
                "filter": {"field": "kind", "op": "eq", "values": list(KINDS)},
                "view": "ids",
                "skip": count,
                "limit": SEARCH_LIMIT,
                "format": "json",
            },
            READ_TIMEOUT_SEC,
        )
        if result.get("isError"):
            raise RuntimeError(result.get("content"))
        found = result["structuredContent"]
        count += found.get("returned", 0)
        notes += [note for note in found.get("notes") or [] if "Additional properties" in note]
        # 全件を返却した（返却が 0 件の場合は、件数の不足として呼び出し元が判定する）
        if count >= found["total_count"] or found.get("returned", 0) == 0:
            return count, notes
