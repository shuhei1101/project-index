"""`write_nav` の操作 1 件を、`nav` の複製のタブと group に当てる処理。"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from project_index.shared.errors import InvalidArgumentError, Violation

if TYPE_CHECKING:
    from collections.abc import MutableMapping

    from project_index.features.admin.types import NavOperation

__all__ = ["NAV_ITEM_SEPARATOR", "apply_nav_operation"]

NAV_ITEM_SEPARATOR = " > "


def _nav_invalid_argument(index: int, rule: str, fix: str = "") -> InvalidArgumentError:
    """`operations[{index}]` の違反 1 件の `InvalidArgumentError` を作る。"""
    return InvalidArgumentError(
        message="引数が正しくありません: 1 件",
        violations=[Violation(path=f"operations[{index}]", rule=rule, fix=fix)],
    )


def _find_tab(
    tabs: list[MutableMapping[str, Any]], title: str, index: int
) -> MutableMapping[str, Any]:
    """名前でタブを引く（無ければ今のタブの名前を添えた `InvalidArgumentError`）。"""
    found = next((tab for tab in tabs if tab.get("title") == title), None)
    if found is None:
        names = "、".join(str(tab.get("title")) for tab in tabs) or "なし"
        raise _nav_invalid_argument(index, f"タブ {title} がありません", f"今のタブ: {names}")
    return found


def _find_group(
    items: list[Any], name: str, index: int
) -> tuple[list[Any], MutableMapping[str, Any]]:
    """名前で `group` を引き、親の並びとその項目を返す。"""
    found = next(
        (item for item in items if item.get("group") == name or item.get("title") == name), None
    )
    if found is None:
        names = "、".join(str(item["group"]) for item in items if "group" in item) or "なし"
        raise _nav_invalid_argument(index, f"group {name} がありません", f"今の group: {names}")
    if "group" not in found:
        raise _nav_invalid_argument(index, f"{name} は group ではありません")
    return items, found


def apply_nav_operation(nav: dict[str, Any], operation: NavOperation, index: int) -> None:
    """`nav` の複製に操作 1 件を当てる。"""
    if operation.op in ("add", "update") and operation.value is None:
        raise _nav_invalid_argument(index, f"{operation.op} には value が要ります")
    tabs: list[MutableMapping[str, Any]] = nav.setdefault("tabs", [])
    value = copy.deepcopy(operation.value or {})
    # item が無い操作はタブ、ある操作は group に当てる
    if operation.item is None:
        _apply_tab_operation(tabs, operation, value, index)
        return
    parent, group = _nested_group(_find_tab(tabs, operation.tab, index), operation.item, index)
    if operation.op == "add":
        children: list[Any] = group.setdefault("items", [])
        if "group" in value and any(item.get("group") == value["group"] for item in children):
            raise _nav_invalid_argument(index, f"group {value['group']} は既にあります")
        children.append(value)
    elif operation.op == "update":
        group.update(value)
    else:
        parent.remove(group)


def _apply_tab_operation(
    tabs: list[MutableMapping[str, Any]],
    operation: NavOperation,
    value: dict[str, Any],
    index: int,
) -> None:
    """タブを追加・修正・削除する。"""
    if operation.op == "add":
        if any(tab.get("title") == operation.tab for tab in tabs):
            raise _nav_invalid_argument(index, f"タブ {operation.tab} は既にあります")
        tabs.append(value)
        return
    tab = _find_tab(tabs, operation.tab, index)
    if operation.op == "update":
        tab.update(value)
    else:
        tabs.remove(tab)


def _nested_group(
    tab: MutableMapping[str, Any], item: str, index: int
) -> tuple[list[Any], MutableMapping[str, Any]]:
    """`{group} > {group}` の名前の並びで入れ子の group をたどり、親の並びとその group を返す。"""
    parent: list[Any] = tab.setdefault("items", [])
    group: MutableMapping[str, Any] | None = None
    for name in item.split(NAV_ITEM_SEPARATOR):
        if group is not None:
            parent = group.setdefault("items", [])
        parent, group = _find_group(parent, name, index)
    if group is None:
        msg = "nav の項目が見つかりません"
        raise RuntimeError(msg)
    return parent, group
