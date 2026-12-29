"""参照の型の項目のパスの解決と、配列の x-key の取得。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from project_index.features.documents.field_paths import (
    invalid_path,
    join_tokens,
    plain_tokens,
)
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.schema_merge import (
    find_keyword_schema,
    find_property_schema,
    merge_ref_siblings,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from project_index.shared.json_types import YamlMapping


# 参照の型の項目のパスの先頭
REF_PATH_PREFIX = "#"


def array_x_key(data: YamlMapping, schema: YamlMapping, path: str) -> str | None:
    """`add_to`・`remove_from` のキーの項目のパスが指す配列のスキーマの `x-key` を返す。"""
    # キーの項目のパスをキーと位置の並びに解く（`#` で始まるパスは x-key の値で要素の位置を解く）
    if path.startswith(REF_PATH_PREFIX):
        tokens = resolve_ref_path(data, schema, path[len(REF_PATH_PREFIX) :])
    else:
        tokens = plain_tokens(
            path, "は配列として指せません。`#` で始めて x-key の値で要素を指してください"
        )
    # スキーマを最上位から並びの順にたどる（位置は配列の items、キーは辞書の項目へ進む）
    node = _schema_node(schema, schema)
    for token in tokens:
        child = (
            find_keyword_schema(node, "items")
            if isinstance(token, int)
            else _property_schema(node, token)
        )
        node = _schema_node(schema, child)
    key = _x_key(node)
    return key if isinstance(key, str) else None


REF_PATH_EXAMPLE = (
    "例 `#functions[save].process`・`#functions[save#2].process`・`#notes[main.py の補足]`"
)


# 参照の型の項目のパスの名前（`[`・`]`・`.` を含まない）
REF_NAME_PATTERN = re.compile(r"[^.\[\]]+")


ORDER_PATTERN = re.compile(r"(.*)#(\d+)")


def resolve_ref_path(
    data: YamlMapping,
    schema: YamlMapping,
    path: str,
    *,
    missing_last: bool = False,
) -> list[str | int]:
    """参照の型の項目のパス（`#` の後）を、文書と種類のスキーマでキーと位置の並びに解く。

    `missing_last` が真のとき、最後の区切りが辞書のキーなら、そのキーが無くても並びに加える。
    """
    tokens: list[str | int] = []
    current: object = data
    node = _schema_node(schema, schema)
    parts = _split_ref_path(path)
    for index, (key, bracketed) in enumerate(parts):
        # 配列に対する `[...]` は、スキーマの `x-key` の値で要素を選ぶ（要素の実在を求める）
        if bracketed and is_list(current):
            position = _element_position(current, node, key, path, tokens)
            tokens.append(position)
            current = current[position]
            node = _schema_node(schema, find_keyword_schema(node, "items"))
            continue
        # 最後の区切りが辞書の無いキーで、無いキーを許す: 書き込み先のキーとして加えて終える
        if missing_last and index == len(parts) - 1 and is_dict(current) and key not in current:
            tokens.append(key)
            break
        if not is_dict(current) or key not in current:
            raise invalid_path(
                path, f"{path}: {join_tokens(tokens) or '最上位'} にキー {key} がありません"
            )
        tokens.append(key)
        current = current[key]
        node = _schema_node(schema, _property_schema(node, key))
    return tokens


def _split_ref_path(path: str) -> list[tuple[str, bool]]:
    """参照の型の項目のパスを、`[...]` の値か `.` で区切った名前の並びに分ける。

    `[...]` の中の対応の取れた `[` `]` は値の一部にする。
    要素は `(値, True)`（`[...]`）か `(名前, False)`。
    """
    invalid = invalid_path(
        path, f"項目のパス {path} の記載方法が誤っています（{REF_PATH_EXAMPLE}）"
    )
    # 先頭は名前
    head = REF_NAME_PATTERN.match(path)
    if head is None:
        raise invalid
    parts: list[tuple[str, bool]] = [(head.group(), False)]
    position = head.end()
    while position < len(path):
        # `[...]`: 対応する `]` までを値にする
        if path[position] == "[":
            end = _closing_bracket(path, position)
            if end is None:
                raise invalid
            parts.append((path[position + 1 : end], True))
            position = end + 1
            continue
        # `.名前`: `.` の後に空でない名前が要る
        name = REF_NAME_PATTERN.match(path, position + 1) if path[position] == "." else None
        if name is None:
            # 対応する `[` の無い `]`・`]` の直後の名前・空の名前
            raise invalid
        parts.append((name.group(), False))
        position = name.end()
    return parts


def _closing_bracket(path: str, start: int) -> int | None:
    """`start` の `[` に対応する `]` の位置を返す（閉じなければ `None`）。"""
    depth = 0
    for index in range(start, len(path)):
        # `[` で 1 段深く、`]` で 1 段浅くなり、0 に戻った `]` が対応する `]`
        if path[index] == "[":
            depth += 1
        elif path[index] == "]":
            depth -= 1
            if depth == 0:
                return index
    return None


def _element_position(
    elements: list[object],
    node: Mapping[object, object],
    value: str,
    path: str,
    parents: Sequence[str | int],
) -> int:
    """配列のスキーマの `x-key` のキーが `value` の要素の位置を返す（`{値}#{順番}` は順番目）。"""
    key = _x_key(node)
    if not isinstance(key, str):
        raise invalid_path(path, f"{path}: {join_tokens(parents)} は x-key を持たない配列です")
    matches = _positions(elements, key, value)
    if matches:
        return matches[0]
    ordered = ORDER_PATTERN.fullmatch(value)
    if ordered is not None:
        same = _positions(elements, key, ordered.group(1))
        order = int(ordered.group(2))
        if same and 1 <= order <= len(same):
            return same[order - 1]
        if same:
            raise invalid_path(
                path, f"{path}: {key} が {ordered.group(1)} の要素は {len(same)} 個です"
            )
    raise invalid_path(
        path, f"{path}: {join_tokens(parents)} に {key} が {value} の要素がありません"
    )


def _positions(elements: list[object], key: str, value: str) -> list[int]:
    """`key` の値を文字列にしたものが `value` の要素の位置を並べる。"""
    return [
        index
        for index, element in enumerate(elements)
        if is_dict(element) and element.get(key) is not None and str(element[key]) == value
    ]


def _x_key(node: Mapping[object, object]) -> object:
    """配列のスキーマの `x-key` を返却する（最上位に無ければ `allOf` の要素の先頭から探す）。"""
    if "x-key" in node:
        return node["x-key"]
    elements = node.get("allOf")
    if not is_list(elements):
        return None
    found = (_x_key(element) for element in elements if is_dict(element))
    return next((key for key in found if key is not None), None)


def _property_schema(node: Mapping[object, object], key: str) -> object:
    """辞書のスキーマから `key` の項目のスキーマを返す（無ければ `additionalProperties`）。"""
    schema = find_property_schema(node, key)
    return find_keyword_schema(node, "additionalProperties") if schema is None else schema


def _schema_node(
    root: YamlMapping, node: object, visited: frozenset[str] = frozenset()
) -> dict[object, object]:
    """スキーマと `allOf` の要素の `$ref`（`#/...`）を最上位から解き、`$ref` 以外のキーを合わせた辞書を返却する。"""
    current = node
    seen = visited
    while is_dict(current) and isinstance(current.get("$ref"), str):
        reference = str(current["$ref"])
        # 最上位の外を指す参照と、循環する参照は解かない
        if not reference.startswith("#/") or reference in seen:
            break
        seen |= {reference}
        target = _pointer(root, reference)
        rest = {key: value for key, value in current.items() if key != "$ref"}
        # 参照先が無い: 同じ階層のキーのみで続ける
        current = rest if target is None else merge_ref_siblings(target, rest)
    if not is_dict(current):
        return {}
    elements = current.get("allOf")
    if not is_list(elements):
        return current
    # `allOf` の要素は、たどっている途中の `$ref` を引き継いで解く
    return {**current, "allOf": [_schema_node(root, element, seen) for element in elements]}


def _pointer(root: YamlMapping, reference: str) -> object:
    """`#/a/b` の参照が指す値を返す（たどれなければ `None`）。"""
    target: object = root
    for part in reference[2:].split("/"):
        target = target.get(part) if is_dict(target) else None
    return target
