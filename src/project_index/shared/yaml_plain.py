"""素の値の辞書の、往復編集の書き出しと同じ YAML の文字列への書き出し。"""

import re
from functools import lru_cache
from typing import TYPE_CHECKING

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.nodes import ScalarNode

from project_index.shared.yaml_io import YAML_INDENT, YAML_WIDTH, dump_roundtrip

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject, YamlValue

__all__ = ["dump_plain"]

# 二重引用符のエスケープが要る文字と、改行として扱われる改行以外の文字
_ESCAPED = re.compile(
    "[^\n -~\u00a0-\u2027\u202a-\ud7ff\ue000-\ufefe\uff00-\ufffd\U00010000-\U0010ffff]"
)
# 引用符なしの文字列の先頭に置けない指示子
_LEADING_INDICATOR = re.compile(r"""[#,\[\]{}&*!|>'"%@` ]|[-?:](?: |\Z)|---|\.\.\.""")
# 空でない行の前の改行（空の行には字下げを付けない）
_LINE_START = re.compile(r"\n(?=[^\n])")

_resolver = YAML(typ="rt", pure=True).resolver
# 規則は最初の `resolve` で 1 件ずつ追加される: スレッドで共有する前に 1 回呼んで揃える
_TEXT_TAG = str(_resolver.resolve(ScalarNode, "a", (True, False)))


class _UnsupportedValueError(Exception):
    """書式を確定できず、往復編集の書き出しに任せる値。"""


def dump_plain(data: YamlObject) -> str:
    """素の値の辞書を、往復編集の書き出しと同じ文字列にする。"""
    # 空の辞書は、最上位のみ書式が異なる
    if not data:
        return dump_roundtrip(CommentedMap(data))
    try:
        lines = _mapping_lines(data, 0, set())
    except _UnsupportedValueError:
        return dump_roundtrip(CommentedMap(data))
    return "\n".join(lines) + "\n"


def _mapping_lines(data: YamlObject, column: int, seen: set[int]) -> list[str]:
    """空でない辞書を、キーの列を `column` にした行にする。"""
    _enter(data, seen)
    lines: list[str] = []
    for key, value in data.items():
        head = " " * column + _key(key) + ":"
        lines += _entry_lines(head, value, column, seen)
    return lines


def _sequence_lines(items: list[YamlValue], column: int, seen: set[int]) -> list[str]:
    """空でない配列を、`- ` の列を `column` にした行にする。"""
    _enter(items, seen)
    lines: list[str] = []
    for item in items:
        # 配列の中の null と、空でない配列: 書式がほかの値と異なる
        if item is None or (type(item) is list and item):
            raise _UnsupportedValueError
        # 空でない辞書: 最初のキーを `- ` と同じ行に置く
        if type(item) is dict and item:
            nested = _mapping_lines(item, column + 2, seen)
            lines += [" " * column + "- " + nested[0][column + 2 :], *nested[1:]]
        else:
            lines += _entry_lines(" " * column + "-", item, column, seen)
    return lines


def _entry_lines(head: str, value: YamlValue, column: int, seen: set[int]) -> list[str]:
    """`{キー}:` か `-` の後ろに値を続けた行にする。"""
    # 空でない辞書・配列: 次の行から字下げして並べる
    if type(value) is dict and value:
        return [head, *_mapping_lines(value, column + YAML_INDENT["mapping"], seen)]
    if type(value) is list and value:
        return [head, *_sequence_lines(value, column + YAML_INDENT["offset"], seen)]
    if type(value) is dict or type(value) is list:
        _enter(value, seen)
        return [head + (" {}" if type(value) is dict else " []")]
    if type(value) is str and "\n" in value:
        return [f"{head} {_literal(value, column + YAML_INDENT['mapping'])}"]
    # 値なし（null）は、後ろに空白を付けない
    line = head if value is None else f"{head} {_inline(value)}"
    # 幅を超える行は、空白の位置で折り返される
    if len(line) > YAML_WIDTH:
        raise _UnsupportedValueError
    return [line]


def _enter(value: YamlObject | list[YamlValue], seen: set[int]) -> None:
    """辞書・配列のオブジェクトを記録する（2 回目の出現はアンカーとエイリアスになる）。"""
    if id(value) in seen:
        raise _UnsupportedValueError
    seen.add(id(value))


def _key(key: str) -> str:
    """キーを引用符なしで返す。"""
    # ruamel.yaml が 1 行で書き出すキーの上限 128 から、長さに加えて数えられるタグ `!!str` を引いた値
    length_limit = 128 - len("!!str")
    if type(key) is not str or len(key) >= length_limit or "\n" in key or _inline(key) != key:
        raise _UnsupportedValueError
    return key


def _inline(value: YamlValue) -> str:
    """改行を含まないスカラーを 1 行の書式にする。"""
    if type(value) is str:
        # 短い文字列（キー・タグ・状態・日時）は繰り返し出るため、判定の結果を保持する
        cached_length = 40
        return _cached_text(value) if len(value) <= cached_length else _text(value)
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    # 指数表記になる実数・無限大・非数は、ruamel.yaml の書式が `repr` と異なる
    if type(value) is float and re.fullmatch(r"-?\d+\.\d+", repr(value)):
        return repr(value)
    raise _UnsupportedValueError


# 1 件は最大でも約 0.4 KB のため、上限まで保持しても 2 MB に収まる
@lru_cache(maxsize=4096)
def _cached_text(text: str) -> str:
    """短い文字列の書式の判定の結果を保持する。"""
    return _text(text)


def _text(text: str) -> str:
    """改行を含まない文字列を、引用符なし・一重引用符・二重引用符のどれかにする。"""
    if _ESCAPED.search(text):
        raise _UnsupportedValueError
    if _is_plain(text):
        return text
    # `'` を含む: 二重引用符で囲む
    if "'" in text:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"'{text}'"


def _is_plain(text: str) -> bool:
    """引用符なしで書き出しても、同じ文字列として読み込まれるかを返す。"""
    # 空の文字列・指示子・前後の空白: 引用符が要る
    if not text or text[-1] in ": " or ": " in text or " #" in text:
        return False
    if _LEADING_INDICATOR.match(text):
        return False
    # 数値・真偽値・日付などに見える文字列: 引用符が要る
    return str(_resolver.resolve(ScalarNode, text, (True, False))) == _TEXT_TAG


def _literal(text: str, column: int) -> str:
    """改行を含む文字列を、中身の列を `column` にしたブロックのリテラルにする。"""
    # 字下げの数や `+` の指定が付く書式: 往復編集の書き出しに任せる
    if text[0] in " \n" or text.endswith("\n\n") or _ESCAPED.search(text):
        raise _UnsupportedValueError
    indent = "\n" + " " * column
    head = "|" if text.endswith("\n") else "|-"
    return head + indent + _LINE_START.sub(indent, text.removesuffix("\n"))
