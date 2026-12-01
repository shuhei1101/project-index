from __future__ import annotations

import base64
import json

import pytest

from project_index.features.search.cursor import cursor_extras, decode_cursor, encode_cursor
from project_index.shared.errors import InvalidArgumentError


def test_decode_cursor() -> None:
    """往復（正常系）。"""
    # 準備
    cursor = encode_cursor(40, "f1")
    # 実行
    result = decode_cursor(cursor, "f1")
    # 検証
    assert result == 40


def test_decode_cursor_when_other_request() -> None:
    """引数が違う（異常系）。"""
    # 準備
    cursor = encode_cursor(40, "f1")
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        decode_cursor(cursor, "f2")
    assert exc_info.value.violations[0].path == "cursor"


def test_cursor_extras() -> None:
    """往復（正常系）。"""
    # 準備
    cursor = encode_cursor(2, "f1", extras={"s": 7, "t": "2026-12-01T00:00:00+00:00"})
    # 実行
    extras = cursor_extras(cursor)
    offset = decode_cursor(cursor, "f1")
    # 検証
    assert extras == {"s": 7, "t": "2026-12-01T00:00:00+00:00"}
    assert offset == 2


def test_cursor_extras_when_none() -> None:
    """値を持たない（正常系）。"""
    # 準備
    cursor = encode_cursor(2, "f1")
    # 実行
    extras = cursor_extras(cursor)
    # 検証
    assert extras == {}
    assert cursor == encode_cursor(2, "f1", extras=None)


@pytest.mark.parametrize(
    "cursor",
    [
        pytest.param("not base64 !", id="not-base64"),
        pytest.param(
            base64.urlsafe_b64encode(
                json.dumps({"o": 0, "f": "f1", "x": [1]}).encode("utf-8")
            ).decode("ascii"),
            id="extras-not-dict",
        ),
    ],
)
def test_cursor_extras_when_broken(cursor: str) -> None:
    """解読できない（異常系）。"""
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        cursor_extras(cursor)
    assert exc_info.value.violations[0].path == "cursor"
