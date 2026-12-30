"""SQLite の JSON 列の構造の宣言の、参照先の確認と定義の名前の付け替え。

`config_rows.py` と、`config_rows.py` を参照する `row_check.py` の両方が使用するため、どちらにも配置しない。
"""

from typing import TYPE_CHECKING, cast

from project_index.shared.narrowing import as_yaml_object, is_dict, is_list
from project_index.shared.schema_refs import defs_ref, defs_ref_name

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from project_index.shared.json_types import YamlMapping, YamlObject


def _refs(value: object) -> Iterator[str]:
    """値の中の `$ref` を出現の順に返却する。"""
    if is_list(value):
        for item in value:
            yield from _refs(item)
    elif is_dict(value):
        for key, item in value.items():
            # 値が文字列でない `$ref` は、`properties` などの中のキーの名前
            if key == "$ref" and isinstance(item, str):
                yield item
            else:
                yield from _refs(item)


def outside_refs(declaration: YamlMapping) -> list[str]:
    """宣言の中の `$ref` のうち、宣言内の `$defs` にある定義を指さないものを返却する。"""
    names = set(as_yaml_object(declaration.get("$defs")))
    # 重複を除き、出現の順を保つ
    return [
        ref
        for ref in dict.fromkeys(_refs(declaration))
        if (name := defs_ref_name(ref)) is None or name not in names
    ]


def _renamed(value: object, names: Mapping[str, str]) -> object:
    """値の中の `$ref` を、付け替えた定義の名前を指す値に置き換える。"""
    if is_list(value):
        return [_renamed(item, names) for item in value]
    if not is_dict(value):
        return value
    result: dict[object, object] = {}
    for key, item in value.items():
        name = defs_ref_name(item) if key == "$ref" else None
        # 付け替える定義を指す `$ref` のみ置き換え、それ以外は中をたどる
        result[key] = (
            defs_ref(names[name]) if name is not None and name in names else _renamed(item, names)
        )
    return result


def hoist_definitions(prefix: str, declaration: YamlMapping) -> tuple[YamlObject, YamlObject]:
    """宣言の最上位の `$defs` を接頭辞を付けた名前の定義に分け、中の `$ref` をその名前に合わせる。"""
    definitions = as_yaml_object(declaration.get("$defs"))
    names = {name: f"{prefix}.{name}" for name in definitions}
    body = {key: item for key, item in declaration.items() if key != "$defs"}
    # YAML から読んだ値の `$ref` の文字列のみを置き換えるため、値の型は変わらない
    return (
        cast("YamlObject", _renamed(body, names)),
        cast(
            "YamlObject",
            {names[name]: _renamed(item, names) for name, item in definitions.items()},
        ),
    )
