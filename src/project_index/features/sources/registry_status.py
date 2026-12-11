"""配信元の一覧が ID の重なる行を除外するときの状態の差し替え。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.settings.types import SourceStatus
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from project_index.features.settings.types import SourceEntry
    from project_index.features.sources.types import ServedSource

__all__ = ["drop_row", "duplicate_status"]


def drop_row(
    source_id: str,
    index: int,
    entry: SourceEntry,
    sources: dict[str, ServedSource],
    entries: dict[str, tuple[SourceEntry, int]],
    statuses: list[SourceStatus],
) -> list[SourceStatus]:
    """配信中の行を ID の重複で除外し、その行の状態を重複の違反に差し替えた状態の並びを返却する。"""
    del sources[source_id]
    del entries[source_id]
    return [
        duplicate_status(source_id, index, entry) if item.index == index else item
        for item in statuses
    ]


def duplicate_status(source_id: str, index: int, entry: SourceEntry) -> SourceStatus:
    """配信する配信元の ID が他の行と重なる行の状態。"""
    return SourceStatus(
        id=source_id,
        index=index,
        status="not_served",
        config=tuple(entry.config),
        errors=[
            Violation(
                path=f"sources[{index}].id",
                rule=f"{source_id} は既に使用されています",
                fix="sources[].id を別の値にしてください",
            )
        ],
    )
