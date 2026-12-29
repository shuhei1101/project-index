"""検索の続きの位置。"""

from __future__ import annotations

import base64
import binascii
import json
from typing import TYPE_CHECKING

from project_index.shared.errors import InvalidArgumentError, Violation

if TYPE_CHECKING:
    from collections.abc import Mapping

CURSOR_MESSAGE = "cursor は前回と同じ引数で指定してください"


def _invalid(rule: str) -> InvalidArgumentError:
    """`cursor` の違反 1 件の `InvalidArgumentError` を作る。"""
    return InvalidArgumentError(
        message=CURSOR_MESSAGE,
        violations=[
            Violation(path="cursor", rule=rule, fix="前回の next_cursor をそのまま指定してください")
        ],
    )


def encode_cursor(
    offset: int, fingerprint: str, *, extras: Mapping[str, int | str] | None = None
) -> str:
    """次の位置と要求の指紋と続きの取得で使用し直す値を `next_cursor` の文字列にする。"""
    payload: dict[str, object] = {"o": offset, "f": fingerprint}
    # 続きで使用し直す値があるときだけ入れ、無ければ今までと同じ文字列にする
    if extras:
        payload["x"] = dict(extras)
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str, fingerprint: str) -> int:
    """`cursor` から位置を取り出し、要求が前回と同じかを確かめる。"""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        offset, saved = payload["o"], payload["f"]
    except (binascii.Error, ValueError, KeyError, TypeError) as error:
        msg = "cursor を読み込めません"
        raise _invalid(msg) from error
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        msg = "cursor を読み込めません"
        raise _invalid(msg)
    if saved != fingerprint:
        msg = "cursor は前回と別の引数で作られています"
        raise _invalid(msg)
    return offset


def cursor_extras(cursor: str) -> dict[str, int | str]:
    """`cursor` から `encode_cursor` の `extras` を取り出す。"""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
    except (binascii.Error, ValueError, TypeError) as error:
        msg = "cursor を読み込めません"
        raise _invalid(msg) from error
    if not isinstance(payload, dict):
        msg = "cursor を読み込めません"
        raise _invalid(msg)
    extras = payload.get("x", {})  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    # 続きで使用し直す値は辞書だけを受け付ける
    if not isinstance(extras, dict):
        msg = "cursor を読み込めません"
        raise _invalid(msg)
    return {str(key): value for key, value in extras.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
