"""aituber の MCP・アセットの API と、索引のサーバーの検索を呼ぶ共通の処理。"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

AITUBER_URL = "http://127.0.0.1:8785"
AITUBER_MCP = f"{AITUBER_URL}/mcp"
ASSETS_API = f"{AITUBER_URL}/api/library/assets"
DOCS_MCP = "http://127.0.0.1:8786/mcp/"
SEARCH_CWD = "/home/shuhei2441/repo/aituber"
PAYLOADS = Path(
    "/home/shuhei2441/.local/share/aituber/workspaces/"
    "video-creation-20261212-202815-0ad96775-9774-4119-b135-033af7f2ed40/"
    "files/pending-assets/register-payloads.json"
)
IDS = ("aomoya-jump-repeat-2", "aomoya-protest-jump", "aomoya-run-closer")
READ_TIMEOUT_SEC = 30
NOT_FOUND = 404


def _post(
    url: str, body: dict[str, object], headers: dict[str, str], timeout: int
) -> tuple[Any, dict[str, Any]]:
    """JSON-RPC の本文を送信し、(応答のヘッダー, 応答の本文) を返却する。"""
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **headers,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        raw = response.read().decode()
        event = re.search(r"^data: (.*)$", raw, re.MULTILINE)
        return response.headers, json.loads(event.group(1) if event else raw) if raw.strip() else {}


class AituberMcp:
    """aituber の MCP のセッション（with の間のみ開く）。"""

    def __enter__(self) -> AituberMcp:
        headers, _ = _post(
            AITUBER_MCP,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "reflection-work", "version": "1"},
                },
            },
            {},
            READ_TIMEOUT_SEC,
        )
        self._session = {"mcp-session-id": headers["mcp-session-id"]}
        _post(
            AITUBER_MCP,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self._session,
            READ_TIMEOUT_SEC,
        )
        return self

    def __exit__(self, *_: object) -> None:
        request = urllib.request.Request(AITUBER_MCP, method="DELETE", headers=self._session)  # noqa: S310
        urllib.request.urlopen(request, timeout=READ_TIMEOUT_SEC).close()  # noqa: S310

    def request(self, method: str, params: dict[str, object], timeout: int) -> dict[str, Any]:
        """MCP の要求を 1 回送信し、結果を返却する。"""
        body: dict[str, object] = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}
        _, answer = _post(AITUBER_MCP, body, self._session, timeout)
        if "result" not in answer:
            raise RuntimeError(answer)
        return answer["result"]


def payloads() -> list[dict[str, Any]]:
    """登録する 3 件の引数を読む。"""
    return json.loads(PAYLOADS.read_text(encoding="utf-8"))


def asset(asset_id: str) -> dict[str, Any] | None:
    """登録済みのアセットの詳細を取得する（無ければ `None`）。"""
    url = f"{ASSETS_API}/{urllib.parse.quote(asset_id, safe='')}"
    try:
        with urllib.request.urlopen(url, timeout=READ_TIMEOUT_SEC) as response:  # noqa: S310
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == NOT_FOUND:
            return None
        raise


def search_effects(field: str, values: list[str]) -> dict[str, Any]:
    """索引のサーバーで aituber のアセットを検索する。"""
    _, answer = _post(
        DOCS_MCP,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "search_docs",
                "arguments": {
                    "source": "aituber-assets",
                    "cwd": SEARCH_CWD,
                    "filter": {"field": field, "op": "eq", "values": values},
                    "view": "ids",
                    "limit": 50,
                    "format": "json",
                },
            },
        },
        {},
        READ_TIMEOUT_SEC,
    )
    if answer["result"].get("isError"):
        raise RuntimeError(answer["result"].get("content"))
    return answer["result"]["structuredContent"]


def violations(found: dict[str, Any]) -> list[str]:
    """検索の結果から、知らないキーの違反の行を取り出す。"""
    return [note for note in found.get("notes") or [] if "Additional properties" in note]
