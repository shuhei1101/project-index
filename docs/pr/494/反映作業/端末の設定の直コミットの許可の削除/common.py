"""端末の設定の直コミットの許可の削除で、各スクリプトが共有する値と処理。"""

from __future__ import annotations

import http.client
import json
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml

if TYPE_CHECKING:
    from collections.abc import Callable

sys.dont_write_bytecode = True

# project-index の端末の設定の API
API = "http://127.0.0.1:8786"
# 直コミットの許可を変更する配信元
TARGET = "project-index"
# 直コミットの許可を削除する種類（配信元の設定に無い種類）
KINDS = ("module", "docs_folder")
# 配信元の設定（端末の設定の行の config が指す develop のワークツリーのファイル）
CONFIG = Path("/home/shuhei2441/repo/project-index/.claude/worktrees/develop/project-index.yaml")
# スクリプトの全体の待ちの上限。起動する側のコマンドの待ちの上限 600 秒から、安全率 20% を引く
# 要求の待ちと試行の間隔は、全てこの残り時間に収める
TOTAL_SEC = 480
# GET の 1 回の上限。応答を待つタイムアウトで、実測が 1,000 回未満のため、仕様の値と 60 秒の長い方にする
# 仕様の値は、サーバーが配信元の読み込みを待ってから応答する上限（端末の設定の timeouts.source_load_sec。
# この端末は 22 秒、既定は 50 秒）。1 回限りの作業のため、追加の計測はしない
GET_TIMEOUT_SEC = 60
# PATCH の 1 回の上限。配信元の再読み込みの完了まで応答しない長い処理で、進み具合の出力が無いため、
# 実測の最大 2.79 秒（2026-12-22 の 6 回）の 10 倍と 600 秒の長い方にする
PATCH_TIMEOUT_SEC = 600
# 1 回目を含む試行の回数と、指数バックオフの 1 回目の間隔の上限（1 秒・2 秒。0 からのジッター）
ATTEMPTS = 3
BACKOFF_BASE_SEC = 1
# 成功の状態コード・古い version を送信したときの状態コード・一時的なエラーとする状態コード（5xx）の下限
HTTP_OK = 200
HTTP_CONFLICT = 409
HTTP_SERVER_ERROR = 500

_deadline = time.monotonic() + TOTAL_SEC


class TransientError(Exception):
    """一時的な通信エラー（接続の失敗・タイムアウト・5xx）。"""


def _within(timeout: float, last: str = "") -> float:
    """1 回の待ちの上限を、全体の残り時間に収める。残りが無ければ、最後のエラーを添えて `RuntimeError`。"""
    left = _deadline - time.monotonic()
    if left <= 0:
        message = f"スクリプトの全体の待ちの上限（TOTAL_SEC = {TOTAL_SEC} 秒）を超えました。{last}"
        raise RuntimeError(message)
    return min(timeout, left)


def _send(method: str, path: str, timeout: float, body: object | None = None) -> tuple[int, Any]:
    """端末の設定の API を 1 回呼び、状態コードと JSON の本文を返却する。"""
    data = None if body is None else json.dumps(body).encode()
    # 送信先は固定の http の API（API）だけで、file: などの scheme を受けない
    req = urllib.request.Request(  # noqa: S310
        API + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as error:
        text = error.read().decode(errors="replace")
        if error.code >= HTTP_SERVER_ERROR:
            message = f"{method} {path}: {error.code} {text}"
            raise TransientError(message) from error
        return error.code, text
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as error:
        message = f"{method} {path}（待ちの上限 {timeout:.0f} 秒）: {error!r}"
        raise TransientError(message) from error


def _wait(attempt: int, last: str) -> None:
    """次の試行の前に、指数バックオフ + ジッターで待つ（最後の試行の後は待たない）。"""
    if attempt < ATTEMPTS - 1:
        # ジッターは暗号の用途ではない
        time.sleep(_within(random.uniform(0, BACKOFF_BASE_SEC * 2**attempt), last))  # noqa: S311


def fetch() -> tuple[str, dict[str, Any]]:
    """端末の設定の `version` と対象の配信元の行を返却する。取得できなければ `RuntimeError`。"""
    last = ""
    for attempt in range(ATTEMPTS):
        try:
            status, body = _send("GET", "/settings/sources", _within(GET_TIMEOUT_SEC, last))
        except TransientError as error:
            last = str(error)
            _wait(attempt, last)
            continue
        if status != HTTP_OK:
            message = f"GET /settings/sources: {status} {body}"
            raise RuntimeError(message)
        row = next((row for row in body["sources"] if row.get("id") == TARGET), None)
        if row is None:
            message = f"GET /settings/sources: 端末の設定に {TARGET} の行がありません"
            raise RuntimeError(message)
        return body["version"], row
    raise RuntimeError(last)


def apply_kinds(version: str, row: dict[str, Any], plan: Callable[[list[str]], list[str]]) -> None:
    """`write_api_kinds` を `plan` の並びへ書き換える。適用できなければ `RuntimeError`。

    失敗したら行を取り直し、適用済み（`plan` で変わらない）なら終える。
    未適用なら、取り直した `version` と並びから送信内容を組み立て直して再送信する。
    """
    path = f"/settings/sources/{TARGET}"
    last = ""
    for attempt in range(ATTEMPTS):
        kinds = plan(write_api_kinds(row))
        body = {
            "expectedVersion": version,
            "source": {"direct_commit": {"write_api_kinds": kinds}},
        }
        try:
            status, result = _send("PATCH", path, _within(PATCH_TIMEOUT_SEC, last), body)
        except TransientError as error:
            last = str(error)
        else:
            if status == HTTP_OK:
                return
            last = f"PATCH {path}: {status} {result}"
            # 409 は端末の設定が先に変わったとき。取り直した version で再送信する
            if status != HTTP_CONFLICT:
                raise RuntimeError(last)
        _wait(attempt, last)
        version, row = fetch()
        current = write_api_kinds(row)
        if plan(current) == current:
            return
    raise RuntimeError(last)


def allowed_kinds() -> list[str] | None:
    """配信元の設定の `direct_commit.kinds` の種類の ID を返却する。`direct_commit` が無ければ `None`。"""
    config: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    direct: dict[str, Any] | None = config.get("direct_commit")
    if not direct:
        return None
    kinds: list[Any] = direct.get("kinds", [])
    return [_kind_id(kind) for kind in kinds]


def _kind_id(item: object) -> str:
    """種類の要素（文字列か `{id, body}` のオブジェクト）から種類の ID を返却する。"""
    if isinstance(item, str):
        return item
    return str(cast("dict[str, object]", item)["id"])


def write_api_kinds(row: dict[str, Any]) -> list[str]:
    """端末の設定の API の行の `directCommit.writeApiKinds` を返却する。"""
    direct: dict[str, Any] = row.get("directCommit") or {}
    kinds: list[str] = direct.get("writeApiKinds") or []
    return list(kinds)


def with_kinds(kinds: list[str]) -> list[str]:
    """`KINDS` のうち無い種類を加えた並びを返却する。"""
    return [*kinds, *(kind for kind in KINDS if kind not in kinds)]


def without_kinds(kinds: list[str]) -> list[str]:
    """`KINDS` を除いた並びを返却する。"""
    return [kind for kind in kinds if kind not in KINDS]


def fail(step: str, detail: str) -> int:
    """失敗の行と詳細を出して 1 を返却する。"""
    print(f"{step}: failed")
    print(detail, file=sys.stderr)
    return 1
