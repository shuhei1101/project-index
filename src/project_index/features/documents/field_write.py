"""項目の値の設定と削除と、配列の項目の解決。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.field_paths import (
    invalid_path,
    join_tokens,
    plain_tokens,
    walk_tokens,
)
from project_index.features.documents.ref_paths import REF_PATH_PREFIX, resolve_ref_path
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.shared.json_types import YamlMapping, YamlObject


def set_field(data: YamlObject, path: str, value: object) -> None:
    """項目のパスで指した場所へ値を書く。"""
    message = "には書き込めません。`#` で始めて x-key の値で要素を指してください"
    set_tokens(data, plain_tokens(path, message), value, path)


def set_field_at(data: YamlObject, tokens: Sequence[str | int], value: object) -> None:
    """キーと位置の並びで指した場所へ値を書く（`.` を含むキーも 1 つのキー）。"""
    set_tokens(data, tokens, value, join_tokens(tokens))


def set_tokens(data: YamlObject, tokens: Sequence[str | int], value: object, path: str) -> None:
    """キーと位置の並びをたどって値を書く。違反の文には `path` を使う。"""
    current: object = data
    for depth, token in enumerate(tokens[:-1]):
        # 途中のキー・位置が無ければ、次のトークンに合わせて空の配列か辞書を作る
        empty: object = [] if isinstance(tokens[depth + 1], int) else {}
        current = _child(current, token, empty, path, tokens[:depth])
    _put(current, tokens[-1], value, path, tokens[:-1])


def resolve_array(
    data: YamlObject, schema: YamlMapping, path: str, *, create: bool
) -> object | None:
    """`add_to`・`remove_from` のキーの項目のパスを、文書の中の 1 つの値へ解いて返す。"""
    # `#` で始まるパス: スキーマの `x-key` の値で要素を指し、項目を作らない
    if path.startswith(REF_PATH_PREFIX):
        tokens = resolve_ref_path(data, schema, path[len(REF_PATH_PREFIX) :])
        return walk_tokens(data, tokens)[1]
    # `#` で始まらないパス: 要素の選び方を含めば、選んだ要素の値を集めた新規のリストになるため拒否する
    tokens = plain_tokens(
        path, "は配列として指せません。`#` で始めて x-key の値で要素を指してください"
    )
    found, value = walk_tokens(data, tokens)
    if found:
        return value
    # 項目が無い: 追加では空の配列を作り、削除では何もしない
    if not create:
        return None
    set_tokens(data, tokens, [], path)
    return walk_tokens(data, tokens)[1]


def _child(
    current: object, token: str | int, empty: object, path: str, parents: Sequence[str | int]
) -> object:
    """`current` の `token` の値を返す。無ければ `empty` を置いてから返す。"""
    if isinstance(token, int):
        if not is_list(current):
            raise invalid_path(path, f"{path}: {join_tokens(parents)} は配列ではありません")
        if token > len(current):
            raise invalid_path(
                path, f"{path}: 位置 {token} は配列の長さ {len(current)} を超えています"
            )
        if token == len(current):
            current.append(empty)
        return current[token]
    if not is_dict(current):
        raise invalid_path(path, f"{path}: {join_tokens(parents)} は辞書ではありません")
    if token not in current:
        current[token] = empty
    return current[token]


def _put(
    current: object, last: str | int, value: object, path: str, parents: Sequence[str | int]
) -> None:
    """`current` の `last` へ値を書く（配列の末尾の次の位置は追加）。"""
    if isinstance(last, int):
        if not is_list(current):
            raise invalid_path(path, f"{path}: {join_tokens(parents)} は配列ではありません")
        if last > len(current):
            raise invalid_path(
                path, f"{path}: 位置 {last} は配列の長さ {len(current)} を超えています"
            )
        if last == len(current):
            current.append(value)
        else:
            current[last] = value
        return
    if not is_dict(current):
        raise invalid_path(path, f"{path}: {join_tokens(parents)} は辞書ではありません")
    current[last] = value


def delete_field(data: YamlObject, path: str, *, schema: YamlMapping | None = None) -> bool:
    """項目のパスで指した値を削除する。"""
    # `#` で始まるパス: スキーマの `x-key` の値で要素を指す（解けなければ送る）
    if path.startswith(REF_PATH_PREFIX):
        tokens = resolve_ref_path(data, schema or {}, path[len(REF_PATH_PREFIX) :])
    else:
        # `#` で始まらないパス: 要素の選び方を含めば削除先が 1 つに決まらないため拒否する
        tokens = plain_tokens(path, "は削除できません")
    found, parent = walk_tokens(data, tokens[:-1])
    if not found:
        return False
    last = tokens[-1]
    if isinstance(last, int):
        if not is_list(parent) or last >= len(parent):
            return False
        del parent[last]
        return True
    if not is_dict(parent) or last not in parent:
        return False
    del parent[last]
    return True
