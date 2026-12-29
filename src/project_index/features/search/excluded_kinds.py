"""`filter` の `kind` の条件が、行に閉じる違反で除外した行の種類を指すときの通知。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.search.types import Condition

if TYPE_CHECKING:
    from project_index.features.search.types import Group
    from project_index.features.sources.types import ServedSource


def excluded_kind_notes(source: ServedSource, filter: Condition | Group | None) -> list[str]:
    """`filter` の `kind` の条件が値に持つ種類のうち、配信元が除外した行の種類の通知を返却する。"""
    if not source.excluded_rows or filter is None:
        return []
    kinds = _kind_values(filter)
    return [
        f"{source.id}: 種類 {row.kind} は配信から除外しています（{'・'.join(row.errors)}）"
        for row in sorted(source.excluded_rows, key=lambda row: row.kind)
        if row.kind in kinds
    ]


def _kind_values(node: Condition | Group) -> set[str]:
    """条件の木の `field` が `kind` の条件の `values` を集める（`not` の下も含める）。"""
    if isinstance(node, Condition):
        return set(node.values) if node.field == "kind" else set()
    children = [*(node.all_of or []), *(node.any_of or [])]
    if node.not_ is not None:
        children.append(node.not_)
    return {value for child in children for value in _kind_values(child)}
