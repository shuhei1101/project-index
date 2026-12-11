"""項目のパスの解釈と、項目の値の取得。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from project_index.shared.json_types import YamlMapping


PART_PATTERN = re.compile(r"^([^.\[\]]+)((?:\[(?:\d+|[A-Za-z][A-Za-z0-9_]*)?\])*)$")


INDEX_PATTERN = re.compile(r"\[(\d+|[A-Za-z][A-Za-z0-9_]*)?\]")


PATH_EXAMPLE = "例 `a.b[0].c`・`tags[].name`・`tags[main].name`・`**.refs[]`"


ANY_DEPTH = "**"


ANY_DEPTH_PREFIX = f"{ANY_DEPTH}."


@dataclass(frozen=True, slots=True)
class ArraySelector:
    """項目のパスの `[]`・`[{キー}]` が表す、配列から選ぶ要素。"""

    key: str | None


@dataclass(frozen=True, slots=True)
class AnyDepth:
    """項目のパスの先頭の `**` が表す、文書の中のどの深さの辞書からも残りのパスをたどるマーカー。"""


Token = str | int | ArraySelector | AnyDepth


def invalid_path(path: str, message: str) -> InvalidArgumentError:
    """項目のパスの誤りを、違反 1 件の `InvalidArgumentError` にする。"""
    return InvalidArgumentError(message=message, violations=[Violation(path=path, rule=message)])


def parse_field_path(path: str) -> list[Token]:
    """ドット記法・`[n]`・`[]`・`[{キー}]`・先頭の `**.` の項目のパスを、トークンの並びにする。"""
    tokens: list[Token] = []
    parts = path.split(".")
    # 先頭の `**` は、後ろに区切りがあるときだけ「どの深さでも」になる
    if parts[0] == ANY_DEPTH and len(parts) > 1:
        tokens.append(AnyDepth())
        parts = parts[1:]
    for part in parts:
        matched = PART_PATTERN.match(part)
        # `*` を含む区切りは、先頭の `**` 以外の位置には書けない
        if matched is None or "*" in matched.group(1):
            raise invalid_path(
                path, f"項目のパス {path} の記載方法が誤っています（{PATH_EXAMPLE}）"
            )
        tokens.append(matched.group(1))
        for inner in INDEX_PATTERN.findall(matched.group(2)):
            if not inner:
                tokens.append(ArraySelector(key=None))
            elif inner.isdecimal():
                tokens.append(int(inner))
            else:
                tokens.append(ArraySelector(key=inner))
    return tokens


def plain_tokens(path: str, verb: str) -> list[str | int]:
    """要素の選び方を含まないパスを分ける。含めば `InvalidArgumentError` を送る。"""
    tokens = parse_field_path(path)
    if any(isinstance(token, ArraySelector | AnyDepth) for token in tokens):
        raise invalid_path(path, f"{path}: `**`・`[]`・`[{{キー}}]` を含む項目のパス{verb}")
    return _plain(tokens)


def _select(data: object, tokens: Sequence[Token], default: object) -> object:
    """要素の選び方を含む並びをたどり、選んだ要素ごとの値の配列にする。"""
    for depth, token in enumerate(tokens):
        if not isinstance(token, ArraySelector):
            continue
        found, current = walk_tokens(data, _plain(tokens[:depth]))
        if not found or not is_list(current):
            return default
        return _select_elements(current, token, tokens[depth + 1 :])
    found, value = walk_tokens(data, _plain(tokens))
    return value if found else default


def _select_elements(
    elements: list[object], token: ArraySelector, rest: Sequence[Token]
) -> list[object]:
    """配列の要素のうち選び方に当たる要素から、残りのパスの値を集める。"""
    values: list[object] = []
    for element in elements:
        # `[{キー}]` は、そのキーが真の値を持つ辞書の要素だけを選ぶ
        if token.key is not None and not (is_dict(element) and element.get(token.key)):
            continue
        # 残りのパスにも要素の選び方がある: 要素ごとに選んだ値を平らに並べる
        if any(isinstance(item, ArraySelector) for item in rest):
            picked = _select(element, rest, None)
            if is_list(picked):
                values.extend(picked)
            continue
        ok, value = walk_tokens(element, _plain(rest))
        if ok:
            values.append(value)
    return values


def _plain(tokens: Sequence[Token]) -> list[str | int]:
    """要素の選び方を含まない並びを、キーと位置の並びとして読む。"""
    return [token for token in tokens if not isinstance(token, ArraySelector | AnyDepth)]


def walk_tokens(data: object, tokens: Sequence[str | int]) -> tuple[bool, object]:
    """先頭からたどり、たどれたか・たどり着いた値を返す。"""
    current = data
    for token in tokens:
        if isinstance(token, int):
            if not is_list(current) or token >= len(current):
                return False, None
            current = current[token]
        else:
            if not is_dict(current) or token not in current:
                return False, None
            current = current[token]
    return True, current


def join_tokens(tokens: Sequence[str | int]) -> str:
    """キーと位置の並びを項目のパスの文字列に戻す。"""
    text = ""
    for token in tokens:
        if isinstance(token, int):
            text += f"[{token}]"
        else:
            text += f".{token}" if text else token
    return text


def get_field(data: YamlMapping, path: str, *, default: object = None) -> object:
    """項目のパスで指した値を返す。"""
    tokens = parse_field_path(path)
    if isinstance(tokens[0], AnyDepth):
        return _select_any_depth(data, tokens[1:], default)
    return _select(data, tokens, default)


def _dicts(data: object) -> Iterator[dict[object, object]]:
    """値とその中の全ての辞書を、文書の中の出現順（深さ優先。辞書は中の値より先）に返す。"""
    if is_dict(data):
        yield data
        for value in data.values():
            yield from _dicts(value)
    elif is_list(data):
        for value in data:
            yield from _dicts(value)


_MISSING = object()


def _select_any_depth(data: object, rest: Sequence[Token], default: object) -> object:
    """全ての辞書で残りのパスをたどり、たどれた値を出現順に並べる。"""
    spread = any(isinstance(token, ArraySelector) for token in rest)
    values: list[object] = []
    for found in _dicts(data):
        picked = _select(found, rest, _MISSING)
        if picked is _MISSING:
            continue
        # 残りのパスが要素を選ぶときは、辞書ごとの配列を平らにつなぐ
        if spread and is_list(picked):
            values.extend(picked)
        elif not spread:
            values.append(picked)
    return values or default


def field_arrays(data: YamlMapping, path: str) -> list[list[object]]:
    """列名が指す配列を、文書の中の元の配列のまま出現順に返す。"""
    tokens = parse_field_path(path)
    # 末尾の `[]` は配列そのものを指すものとして扱う
    if tokens[-1] == ArraySelector(key=None):
        tokens = tokens[:-1]
    if any(isinstance(token, ArraySelector) for token in tokens):
        raise invalid_path(path, f"{path}: 配列を指す列名ではありません")
    sources: list[object] = list(_dicts(data)) if isinstance(tokens[0], AnyDepth) else [data]
    rest = _plain(tokens)
    arrays: list[list[object]] = []
    for source in sources:
        found, value = walk_tokens(source, rest)
        if found and is_list(value):
            arrays.append(value)
    return arrays
