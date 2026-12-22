"""aituber の MCP・アセットの API と、索引のサーバーの検索を呼ぶ共通の処理。"""

from __future__ import annotations

import contextlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

AITUBER_URL = "http://127.0.0.1:8785"
AITUBER_MCP = f"{AITUBER_URL}/mcp"
ASSETS_API = f"{AITUBER_URL}/api/library/assets"
PAYLOADS = Path(
    "/home/shuhei2441/.local/share/aituber/workspaces/"
    "video-creation-20261212-202815-0ad96775-9774-4119-b135-033af7f2ed40/"
    "files/pending-assets/register-payloads.json"
)
IDS = ("aomoya-jump-repeat-2", "aomoya-protest-jump", "aomoya-run-closer")
NOT_FOUND = 404
# 登録・削除 1 件の上限。aituber が索引のサーバーの直コミットを待つ上限 60 秒に、余裕 50% を加える
WRITE_TIMEOUT_SEC = 90


class AituberMcp:
    """aituber の MCP のセッション（with の間のみ開く）。"""

    def __enter__(self) -> AituberMcp:
        self._session = shared.retry(self._open) or {}
        return self

    def _open(self) -> dict[str, str]:
        """セッションを開き、以降の要求に付けるヘッダーを返却する。"""
        params: dict[str, object] = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "reflection-work", "version": "1"},
        }
        body: dict[str, object] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": params,
        }
        headers, _ = shared.post(AITUBER_MCP, body, timeout=shared.READ_TIMEOUT_SEC)
        session = {"mcp-session-id": headers["mcp-session-id"]}
        initialized: dict[str, object] = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        shared.post(AITUBER_MCP, initialized, timeout=shared.READ_TIMEOUT_SEC, headers=session)
        return session

    def __exit__(self, *_: object) -> None:
        # 閉じられなくても、登録の結果は変わらない（サーバーが使用されないセッションを片付ける）
        request = urllib.request.Request(AITUBER_MCP, method="DELETE", headers=self._session)  # noqa: S310
        with contextlib.suppress(OSError):
            urllib.request.urlopen(request, timeout=shared.READ_TIMEOUT_SEC).close()  # noqa: S310

    def request(self, method: str, params: dict[str, object], timeout: float) -> dict[str, Any]:
        """MCP の要求を 1 回送信し、結果を返却する。"""
        body: dict[str, object] = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}
        _, answer = shared.post(AITUBER_MCP, body, timeout=timeout, headers=self._session)
        if "result" not in answer:
            raise RuntimeError(answer)
        return answer["result"]

    def tools(self) -> dict[str, dict[str, Any]]:
        """ツールの名前 → 定義を取得する。"""
        result = shared.retry(lambda: self.request("tools/list", {}, shared.READ_TIMEOUT_SEC))
        return {tool["name"]: tool for tool in (result or {})["tools"]}


def payloads() -> list[dict[str, Any]]:
    """登録する 3 件の引数を読む。"""
    return json.loads(PAYLOADS.read_text(encoding="utf-8"))


def _asset(asset_id: str) -> dict[str, Any] | None:
    """登録済みのアセットの詳細を 1 回取得する（無ければ `None`）。"""
    url = f"{ASSETS_API}/{urllib.parse.quote(asset_id, safe='')}"
    try:
        with urllib.request.urlopen(  # noqa: S310
            url, timeout=shared.within(shared.READ_TIMEOUT_SEC)
        ) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == NOT_FOUND:
            return None
        raise


def asset(asset_id: str) -> dict[str, Any] | None:
    """登録済みのアセットの詳細を取得する（無ければ `None`）。"""
    return shared.retry(lambda: _asset(asset_id))
