"""YAML・JSON から読んだ型の決まっていない値を、辞書・配列として絞り込む。"""

from typing import TYPE_CHECKING, TypeIs, cast

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject, YamlValue


# 型の決まっていない値（`object`）を `isinstance` で絞ると、要素の型が `Unknown` になり、型検査の違反になる。
# `object` の値は `is_dict`・`is_list` で絞る（`YamlValue` の値は `isinstance` で要素の型まで絞れる）
def is_dict(value: object) -> TypeIs[dict[object, object]]:
    """値が辞書かを判定し、真なら `dict[object, object]` に絞り込む。"""
    return isinstance(value, dict)


def is_list(value: object) -> TypeIs[list[object]]:
    """値が配列かを判定し、真なら `list[object]` に絞り込む。"""
    return isinstance(value, list)


def as_yaml_object(value: object) -> YamlObject:
    """YAML から読んだ値を、キーを文字列とする辞書として返す（辞書でなければ空の辞書）。"""
    # YAML から読んだ辞書のキーは文字列
    return cast("YamlObject", value) if isinstance(value, dict) else {}


def as_yaml_list(value: object) -> list[YamlValue]:
    """YAML から読んだ値を配列として返す（配列でなければ空の配列）。"""
    return cast("list[YamlValue]", value) if isinstance(value, list) else []


def as_optional_str(value: object) -> str | None:
    """値を文字列にする（`None` は `None` のまま）。"""
    return None if value is None else str(value)
