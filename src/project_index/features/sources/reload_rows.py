"""端末の設定の行の読み直しと、行 1 つの読み込み。"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.history.query import resolve_ref
from project_index.features.settings.types import SourceEntry, SourceStatus
from project_index.features.sources.registry_status import duplicate_status
from project_index.features.sources.service import load_source
from project_index.features.sources.types import ServedSource
from project_index.shared.errors import ProjectIndexError, Violation

if TYPE_CHECKING:
    import contextlib
    from collections.abc import Callable

    from project_index.features.settings.types import TerminalConfig
    from project_index.features.sources.schema_ref import SchemaRefLookup
    from project_index.features.sources.types import ExclusionCheck

logger = logging.getLogger(__name__)

# 前に読んだ行ごとの、行と配信中の配信元（無ければ None）と状態
type PreviousRow = tuple[SourceEntry, ServedSource | None, SourceStatus]


@dataclass(frozen=True, slots=True)
class RebuiltRows:
    """端末の設定の行を全て読み直した、配信中の配信元・状態・行の対応と、読み込んだ行の位置。"""

    sources: dict[str, ServedSource]
    statuses: list[SourceStatus]
    # 配信中の ID → 読んだ端末の設定の行と位置
    entries: dict[str, tuple[SourceEntry, int]]
    # 使い回さずに読み込んだ行の位置
    loaded: list[int]


def rebuild_rows(
    terminal: TerminalConfig,
    lookup: SchemaRefLookup,
    exclusion_check: ExclusionCheck,
    previous: list[PreviousRow] | None = None,
) -> RebuiltRows:
    """端末の設定の行を順に読み、配信する配信元の ID が先の行と重なる後の行を外す。"""
    rebuilt = RebuiltRows(sources={}, statuses=[], entries={}, loaded=[])
    used: set[int] = set()
    for index, entry in enumerate(terminal.sources):
        reused = None if previous is None else _reuse(previous, used, entry)
        # 前に読んだ同じ値の行があり、配信中か無効: 配信元と状態を使い回して位置だけ替える
        if reused is not None:
            served, old = reused
            status = dataclasses.replace(old, index=index)
        else:
            # 変わった行か、配信していなかった行: 読み込む
            served, status = load_source(
                entry, index=index, lookup=lookup, exclusion_check=exclusion_check
            )
            rebuilt.loaded.append(index)
        # 配信する配信元の ID が先の行と重なるときは、後の行を外す
        if served is not None and served.id in rebuilt.sources:
            status = duplicate_status(served.id, index, entry)
            served = None
        if served is not None:
            rebuilt.sources[served.id] = served
            rebuilt.entries[served.id] = (entry, index)
        rebuilt.statuses.append(status)
    return rebuilt


def load_row(
    entry: SourceEntry,
    index: int,
    lookup: SchemaRefLookup,
    unit: Callable[[], contextlib.AbstractContextManager[None]],
    exclusion_check: ExclusionCheck,
) -> tuple[ServedSource | None, SourceStatus]:
    """行を読む。例外のときは、その行を配信しない状態にする。"""
    try:
        return load_source(
            entry, index=index, lookup=lookup, unit=unit, exclusion_check=exclusion_check
        )
    except Exception as error:
        logger.exception("配信元の行の読み込みに失敗した（sources[%s]）", index)
        return None, SourceStatus(
            id=entry.id or f"sources[{index}]",
            index=index,
            status="not_served",
            config=tuple(entry.config),
            errors=[
                Violation(
                    path=f"sources[{index}]",
                    rule=f"読み込みに失敗しました（{type(error).__name__}: {error}）",
                    fix="エラーログを確かめ、reload で再読み込みしてください",
                )
            ],
        )


def current_commit(source: ServedSource) -> str | None:
    """配信元の `default_ref` の今の commit。解けなければ `None`。"""
    if source.repo_root is None:
        return None
    default_ref = source.config.default_ref
    try:
        return resolve_ref(source.repo_root, default_ref, date_base=default_ref).commit
    except ProjectIndexError:
        return None


def _reuse(
    previous: list[PreviousRow], used: set[int], entry: SourceEntry
) -> tuple[ServedSource | None, SourceStatus] | None:
    """前に読んだ行のうち、値が同じで使っていない行の配信元と状態を返す（`not_served` は使い回さない）。"""
    for position, (old_entry, served, status) in enumerate(previous):
        if position in used or old_entry != entry:
            continue
        if status.status == "not_served":
            return None
        used.add(position)
        return served, status
    return None
