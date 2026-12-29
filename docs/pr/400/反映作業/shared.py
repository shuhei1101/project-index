"""反映作業のスクリプトが共有する、待ちの上限・再試行・索引のサーバーの検索。"""

from __future__ import annotations

import http.client
import json
import random
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

# スクリプトの全体の待ちの上限。起動する側のコマンドの待ちの上限 300 秒から、安全率 20% を引く
TOTAL_SEC = 240
# 読み取りの HTTP の上限。最も重い検索の実測の最大 0.9 秒の 10 倍（3 回計測）を切り上げる
READ_TIMEOUT_SEC = 10
# 1 回目を含む試行の回数と、指数バックオフの基準。待ちは最大でも 2 + 4 = 6 秒で、読み取り 3 回と合わせて 36 秒に収まる
ATTEMPTS = 3
BACKOFF_BASE_SEC = 2
SERVER_ERROR = 500

DOCS_MCP = "http://127.0.0.1:8786/mcp/"
SEARCH_CWD = "/home/shuhei2441/repo/aituber"
SEARCH_LIMIT = 50
EFFECT_KINDS = ("asset_visual_effect", "asset_audio_effect")

_deadline = time.monotonic() + TOTAL_SEC


class TransientError(Exception):
    """再試行で回復し得る失敗。"""


class RateLimitError(Exception):
    """GitHub のレートリミット（`reset_at` は回復の時刻の UNIX 時間）。"""

    def __init__(self, message: str, reset_at: float) -> None:
        super().__init__(message)
        self.reset_at = reset_at


def remaining() -> float:
    """スクリプトの全体の待ちの上限までの残り時間を返却する。"""
    return _deadline - time.monotonic()


def within(timeout: float) -> float:
    """1 回の待ちの上限を、全体の残り時間に収める。"""
    left = remaining()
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


def _wait_sec(error: Exception, attempt: int) -> float:
    """次の試行までの待ちを決める（再試行しない失敗はそのまま送出する）。"""
    # レートリミット: 回復の時刻まで待つ。全体の上限を超える場合は待たずに止める
    if isinstance(error, RateLimitError):
        wait = max(error.reset_at - time.time(), 0) + 1
        if wait >= remaining():
            reset = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(error.reset_at))
            msg = f"{error}（回復の時刻: {reset}）"
            raise RuntimeError(msg) from error
        return wait
    if not _is_transient(error):
        raise error
    # 一時的な通信エラー: 指数バックオフとジッター
    return random.uniform(0, BACKOFF_BASE_SEC * 2 ** (attempt - 1))  # noqa: S311


def retry[T](action: Callable[[], T], *, applied: Callable[[], bool] | None = None) -> T | None:
    """一時的な失敗を上限つきで再試行する。

    書き込みは `applied` を渡し、再試行の前に適用済みかを再判定する（適用済みなら `None` を返却する）。
    """
    for attempt in range(1, ATTEMPTS):
        try:
            return action()
        except Exception as error:  # noqa: BLE001
            time.sleep(_wait_sec(error, attempt))
        if applied is not None and applied():
            return None
    return action()


def post(
    url: str, body: dict[str, object], *, timeout: float, headers: dict[str, str] | None = None
) -> tuple[Any, dict[str, Any]]:
    """JSON-RPC の本文を 1 回送信し、(応答のヘッダー, 応答の本文) を返却する。"""
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(request, timeout=within(timeout)) as response:  # noqa: S310
        raw = response.read().decode()
        event = re.search(r"^data: (.*)$", raw, re.MULTILINE)
        return response.headers, json.loads(event.group(1) if event else raw) if raw.strip() else {}


def call_tool(
    url: str, name: str, arguments: dict[str, object], *, timeout: float
) -> dict[str, Any]:
    """セッションを持たない MCP のツールを 1 回呼び、結果を返却する。"""
    params: dict[str, object] = {"name": name, "arguments": arguments}
    body: dict[str, object] = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    return post(url, body, timeout=timeout)[1]["result"]


def search_assets(field: str, values: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """索引のサーバーで aituber のアセットを全件検索し、(文書の ID, 注意の行) を返却する。"""
    ids: list[str] = []
    notes: list[str] = []
    while True:
        result = call_tool(
            DOCS_MCP,
            "search_docs",
            {
                "source": "aituber-assets",
                "cwd": SEARCH_CWD,
                "filter": {"field": field, "op": "eq", "values": list(values)},
                "view": "ids",
                "skip": len(ids),
                "limit": SEARCH_LIMIT,
                "format": "json",
            },
            timeout=READ_TIMEOUT_SEC,
        )
        if result.get("isError"):
            raise RuntimeError(result.get("content"))
        found = result["structuredContent"]
        page = [item["id"] for item in found.get("items", [])]
        ids += page
        notes += found.get("notes") or []
        # 全件を返却したか、続きが無い
        if len(ids) >= found["total_count"] or not page:
            return ids, notes


def effect_violations() -> tuple[int, list[str]]:
    """映像・音声のエフェクトを全件検索し、(文書の件数, 知らないキーの違反の行) を返却する。"""
    ids, notes = search_assets("kind", EFFECT_KINDS)
    return len(ids), [note for note in notes if "Additional properties" in note]
