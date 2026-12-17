"""`write_nav` の操作 1 件を、`nav` の複製のタブと group に当てる処理。"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, assert_never

from project_index.shared.errors import InvalidArgumentError, Violation

if TYPE_CHECKING:
    from project_index.features.admin.types import NavOperation
    from project_index.shared.json_types import YamlObject, YamlValue

__all__ = ["NAV_ITEM_SEPARATOR", "apply_nav_operation"]

NAV_ITEM_SEPARATOR = " > "


def _nav_invalid_argument(index: int, rule: str, fix: str = "") -> InvalidArgumentError:
    """`operations[{index}]` の違反 1 件の `InvalidArgumentError` を作る。"""
    return InvalidArgumentError(
        message="引数が正しくありません: 1 件",
        violations=[Violation(path=f"operations[{index}]", rule=rule, fix=fix)],
    )


def _child_list(node: YamlObject, key: str) -> list[YamlValue]:
    """`node[key]` の配列を返す（無ければ空の配列を入れる）。"""
    value = node.setdefault(key, [])
    if not isinstance(value, list):
        msg = f"nav の {key} が配列ではありません"
        raise TypeError(msg)
    return value


def _objects(items: list[YamlValue]) -> list[YamlObject]:
    """配列のうちマッピングの要素だけを並べる。"""
    return [item for item in items if isinstance(item, dict)]


def _find_tab(tabs: list[YamlValue], title: str, index: int) -> YamlObject:
    """名前でタブを引く（無ければ今のタブの名前を添えた `InvalidArgumentError`）。"""
    found = next((tab for tab in _objects(tabs) if tab.get("title") == title), None)
    if found is None:
        names = "、".join(str(tab.get("title")) for tab in _objects(tabs)) or "なし"
        raise _nav_invalid_argument(index, f"タブ {title} がありません", f"今のタブ: {names}")
    return found


def _find_group(items: list[YamlValue], name: str, index: int) -> YamlObject:
    """名前で `group` を引く。"""
    found = next(
        (
            item
            for item in _objects(items)
            if item.get("group") == name or item.get("title") == name
        ),
        None,
    )
    if found is None:
        names = "、".join(str(item["group"]) for item in _objects(items) if "group" in item)
        raise _nav_invalid_argument(
            index, f"group {name} がありません", f"今の group: {names or 'なし'}"
        )
    if "group" not in found:
        raise _nav_invalid_argument(index, f"{name} は group ではありません")
    return found


def apply_nav_operation(nav: YamlObject, operation: NavOperation, index: int) -> None:
    """`nav` の複製に操作 1 件を当てる。"""
    if operation.op in ("add", "update") and operation.value is None:
        raise _nav_invalid_argument(index, f"{operation.op} には value が要ります")
    tabs = _child_list(nav, "tabs")
    value: YamlObject = copy.deepcopy(operation.value or {})
    # item が無い操作はタブ、ある操作は group に当てる
    if operation.item is None:
        _apply_tab_operation(tabs, operation, value, index)
        return
    parent, group = _nested_group(_find_tab(tabs, operation.tab, index), operation.item, index)
    match operation.op:
        case "add":
            children = _child_list(group, "items")
            if "group" in value and any(
                item.get("group") == value["group"] for item in _objects(children)
            ):
                raise _nav_invalid_argument(index, f"group {value['group']} は既にあります")
            children.append(value)
        case "update":
            group.update(value)
        case "remove":
            parent.remove(group)
        case _:
            assert_never(operation.op)


def _apply_tab_operation(
    tabs: list[YamlValue],
    operation: NavOperation,
    value: YamlObject,
    index: int,
) -> None:
    """タブを追加・修正・削除する。"""
    match operation.op:
        case "add":
            if any(tab.get("title") == operation.tab for tab in _objects(tabs)):
                raise _nav_invalid_argument(index, f"タブ {operation.tab} は既にあります")
            tabs.append(value)
        case "update":
            _find_tab(tabs, operation.tab, index).update(value)
        case "remove":
            tabs.remove(_find_tab(tabs, operation.tab, index))
        case _:
            assert_never(operation.op)


def _nested_group(tab: YamlObject, item: str, index: int) -> tuple[list[YamlValue], YamlObject]:
    """`{group} > {group}` の名前の並びで入れ子の group をたどり、親の並びとその group を返す。"""
    parent = _child_list(tab, "items")
    group: YamlObject | None = None
    for name in item.split(NAV_ITEM_SEPARATOR):
        if group is not None:
            parent = _child_list(group, "items")
        group = _find_group(parent, name, index)
    if group is None:
        msg = "nav の項目が見つかりません"
        raise RuntimeError(msg)
    return parent, group
