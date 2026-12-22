"""検索の照合で比べる文字列の正規化と、値の中の文字列の取り出し。"""

from __future__ import annotations

import unicodedata

from project_index.shared.narrowing import is_dict, is_list

# 照合用の文字列の値の区切り。この文字を含む単語の条件は、候補を絞り込まない
LEAF_SEPARATOR = "\0"


def normalize_text(text: str) -> str:
    """NFKC と casefold をした文字列にする。"""
    return unicodedata.normalize("NFKC", text).casefold()


def string_leaves(value: object) -> list[str]:
    """入れ子の値から文字列の葉を集める（辞書のキーと、文字列以外の値は含まない）。"""
    if isinstance(value, str):
        return [value]
    if is_dict(value):
        return [leaf for item in value.values() for leaf in string_leaves(item)]
    if is_list(value):
        return [leaf for item in value for leaf in string_leaves(item)]
    return []


def joined_match_text(value: object) -> str:
    """値の全ての文字列を正規化し、区切りでつないだ文字列にする。"""
    # 1 件ずつ正規化してからつなぎ、隣り合う値をまたぐ単語に一致させない
    return LEAF_SEPARATOR.join(normalize_text(leaf) for leaf in string_leaves(value))
