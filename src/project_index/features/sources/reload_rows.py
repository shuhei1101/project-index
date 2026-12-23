"""端末の設定の行の読み直しと、行 1 つの読み込み。"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.history.query import resolve_ref
from project_index.features.settings.types import SourceEntry, SourceStatus
from project_index.features.sources.registry_status import (
    SourceRows,
    duplicate_status,
    row_at,
    settle_row,
)
from project_index.features.sources.service import load_source
from project_index.features.sources.types import ServedSource
from project_index.integrations.git import GitError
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
# 読み込んだ行の、配信元（配信しなければ None）と状態
type LoadedRow = tuple[ServedSource | None, SourceStatus]


@dataclass(frozen=True, slots=True)
class RebuiltRows:
    """端末の設定の行を全て読み直した、配信中の配信元・状態・行の対応と、読み込んだ行の位置。"""

    sources: dict[str, ServedSource]
    statuses: list[SourceStatus]
    # 配信中の ID → 読んだ端末の設定の行と位置
    entries: dict[str, tuple[SourceEntry, int]]
    # 使い回さずに読み込んだ行の位置
    loaded: list[int]


def previous_rows(entries: list[SourceEntry], rows: SourceRows) -> list[PreviousRow]:
    """前に読んだ行ごとに、行と配信中の配信元（無ければ None）と状態を並べる。"""
    found = [(entry, *row_at(rows, index)) for index, entry in enumerate(entries)]
    return [(entry, served, status) for entry, served, status in found if status is not None]


def rebuild_rows(
    terminal: TerminalConfig,
    lookup: SchemaRefLookup,
    exclusion_check: ExclusionCheck,
    previous: list[PreviousRow] | None = None,
    *,
    reuse: bool = True,
) -> RebuiltRows:
    """端末の設定の行を順に読み、配信する配信元の ID が先の行と重なる後の行を外す。

    `reuse` が偽のときは同じ値の行も読み込み、前に読んだ行は一時的な失敗のときの維持にのみ使用する。
    """
    rebuilt = RebuiltRows(sources={}, statuses=[], entries={}, loaded=[])
    used: set[int] = set()
    for index, entry in enumerate(terminal.sources):
        before, old = _match_previous(previous or [], used, entry)
        # 前に読んだ同じ値の行があり、配信中か無効で再試行中でない: 配信元と状態を使い回して位置だけ替える
        if reuse and old is not None and old.status != "not_served" and old.retry_reason is None:
            served, status = before, dataclasses.replace(old, index=index)
        else:
            # 変わった行・配信していなかった行・再試行中の行: 読み込む
            loaded, loaded_status = load_source(
                entry, index=index, lookup=lookup, exclusion_check=exclusion_check
            )
            # 一時的に失敗した行は、同じ値の行で配信中だった配信元での配信を続ける
            served, status = settle_row(before, old, loaded, loaded_status)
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
    except GitError as error:
        if not error.temporary:
            raise
        # 確認できない間は、今の配信元での配信を続ける
        return None


def _match_previous(
    previous: list[PreviousRow], used: set[int], entry: SourceEntry
) -> tuple[ServedSource | None, SourceStatus | None]:
    """前に読んだ行のうち、値が同じで使っていない行の配信元と状態を返す（無ければどちらも `None`）。"""
    for position, (old_entry, served, status) in enumerate(previous):
        if position in used or old_entry != entry:
            continue
        used.add(position)
        return served, status
    return None, None
