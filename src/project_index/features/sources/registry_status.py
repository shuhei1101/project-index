"""配信元の一覧の行の差し替えと、ID の重なる行の除外、一時的な失敗のときの前の設定での配信の維持。"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from project_index.features.settings.types import SourceEntry, SourceStatus
from project_index.features.sources.types import ServedSource
from project_index.shared.errors import Violation

__all__ = ["SourceRows", "drop_row", "duplicate_status", "place_row", "row_at", "settle_row"]


@dataclass(frozen=True, slots=True)
class SourceRows:
    """配信中の配信元・行の対応・状態の組。"""

    sources: dict[str, ServedSource]
    # 配信中の ID → 読んだ端末の設定の行と位置
    entries: dict[str, tuple[SourceEntry, int]]
    # `sources[]` の順の状態
    statuses: list[SourceStatus]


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


def row_at(rows: SourceRows, index: int) -> tuple[ServedSource | None, SourceStatus | None]:
    """行の位置の、配信中の配信元と状態を返す（無ければ `None`）。"""
    status = next((item for item in rows.statuses if item.index == index), None)
    owned = [rows.sources[key] for key, (_, position) in rows.entries.items() if position == index]
    return (owned[0] if owned else None), status


def place_row(
    rows: SourceRows,
    entry: SourceEntry,
    index: int,
    served: ServedSource | None,
    status: SourceStatus,
) -> tuple[SourceRows, bool]:
    """読み込んだ行 1 つを一覧に加えるか差し替え、ID が重なる後の位置の行を除外する。"""
    entries = {key: owner for key, owner in rows.entries.items() if owner[1] != index}
    sources = {key: source for key, source in rows.sources.items() if key in entries}
    statuses = [item for item in rows.statuses if item.index != index]
    dropped = False
    if served is not None and served.id in entries:
        other_entry, other = entries[served.id]
        if other < index:
            # 先の位置の行が配信中: この行を配信しない
            status = duplicate_status(served.id, index, entry)
            served = None
        else:
            # 後の位置の行が配信中: その行を除外し、この行を配信する
            statuses = drop_row(served.id, other, other_entry, sources, entries, statuses)
            dropped = True
    if served is not None:
        sources[served.id] = served
        entries[served.id] = (entry, index)
    statuses.append(status)
    statuses.sort(key=lambda item: item.index)
    return SourceRows(sources=sources, entries=entries, statuses=statuses), dropped


def settle_row(
    previous: ServedSource | None,
    previous_status: SourceStatus | None,
    served: ServedSource | None,
    status: SourceStatus,
) -> tuple[ServedSource | None, SourceStatus]:
    """一時的に失敗した行の結果を採用するか、前の配信元を維持するかを決める。"""
    # 一時的な失敗でないか、前の配信元が無い: 新しい結果を採用する
    if status.retry_reason is None or previous is None or previous_status is None:
        return served, status
    excluded = {row.kind for row in status.excluded_rows}
    # 前に除外した行の一部だけが復帰した: 新しい結果を採用する
    if served is not None and excluded < {row.kind for row in previous_status.excluded_rows}:
        return served, status
    # それ以外: 前の配信元での配信を続け、位置と再試行の理由だけを新しくする
    return previous, dataclasses.replace(
        previous_status, index=status.index, retry_reason=status.retry_reason
    )
