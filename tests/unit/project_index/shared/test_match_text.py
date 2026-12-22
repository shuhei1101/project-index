from __future__ import annotations

from datetime import date

from project_index.shared.match_text import (
    LEAF_SEPARATOR,
    joined_match_text,
    normalize_text,
    string_leaves,
)


def test_normalize_text() -> None:
    """全角・半角と大文字・小文字をそろえる（正常系）。"""
    # 実行
    result = normalize_text("ＡＢＣ ｶﾞ ẞ")
    # 検証
    assert result == "abc ガ ss"


def test_string_leaves() -> None:
    """入れ子の文字列のみを集める（正常系）。"""
    # 準備
    value = {"a": "x", "b": ["y", {"c": "z"}, 1], "d": date(2026, 1, 2)}
    # 実行
    result = string_leaves(value)
    # 検証
    assert result == ["x", "y", "z"]


def test_joined_match_text() -> None:
    """隣り合う値をまたぐ単語に一致しない（正常系）。"""
    # 実行
    result = joined_match_text({"a": "AB", "b": "CD"})
    # 検証
    assert result == f"ab{LEAF_SEPARATOR}cd"
    assert "bc" not in result
