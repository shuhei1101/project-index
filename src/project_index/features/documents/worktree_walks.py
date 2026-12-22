"""ワークツリーをたどった結果と、ワークツリーごとの排他。"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import (
    RSS_FACTOR,
    WALK_ENTRY_BYTES,
    CacheUnit,
)
from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.indexable import walk_tree
from project_index.features.documents.loader import collect_files
from project_index.shared.lru import LruDict
from project_index.shared.runtime import current_record

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.documents.types import LoadResult
    from project_index.features.sources.types import DocumentTable

logger = logging.getLogger(__name__)

# 保持するワークツリーのたどった結果の数（超えたら最も前に使用したものから捨てる）
WORKTREE_KEEP = 20

# たどったファイルの一覧と、行の ID → 『ファイルの収集』の結果を受けて文書を集める関数
type LoadWalked = Callable[[Sequence[str], dict[str, list[str]]], LoadResult]


@dataclass(slots=True)
class WorktreeWalk:
    """ワークツリーをたどった結果（ファイルの一覧・フォルダの更新日時・行ごとの収集の結果）。"""

    files: list[str]
    folders: dict[str, int]
    # 行の定義のハッシュ → 『ファイルの収集』の結果
    collected: dict[str, list[str]]
    # たどった結果の大きさを数える単位
    unit: CacheUnit
    # このフォルダを読み込んだ配信元の ID（読み書きは `WorktreeWalks` の `_lock` の中でする）
    sources: set[str] = field(default_factory=set[str])


class WorktreeWalks:
    """ワークツリーごとにたどった結果を持ち、フォルダの中のファイルが増減したときだけたどり直す。"""

    def __init__(self, ledger: CacheLedger) -> None:
        self.ledger = ledger
        self._lock = threading.Lock()
        self._worktrees: LruDict[Path, WorktreeWalk] = LruDict(keep=WORKTREE_KEEP)
        self._worktree_locks: dict[Path, threading.Lock] = {}

    def lock(self, root: Path) -> threading.Lock:
        """ワークツリーごとの排他を返却する（無ければ作る）。"""
        with self._lock:
            return self._worktree_locks.setdefault(root, threading.Lock())

    def has(self, root: Path) -> bool:
        """ワークツリーを一度でも読み込み終えたかを返却する（使用した順を変えない）。"""
        with self._lock:
            return root in self._worktrees

    def load(
        self,
        source_id: str,
        root: Path,
        tables: list[DocumentTable],
        load_walked: LoadWalked,
    ) -> LoadResult:
        """ワークツリーの文書を、ワークツリーごとの排他の中で、たどった結果を使い回して集める。"""
        waited_from = time.monotonic()
        with self.lock(root):
            record = current_record()
            if record is not None:
                record.add_lock_wait(time.monotonic() - waited_from)
            return self._load(source_id, root, tables, load_walked)

    def clear(self) -> None:
        """全てのたどった結果を捨てる（ワークツリーごとの排他は残す）。"""
        with self._lock:
            for walk in self._worktrees.values():
                self.ledger.set_extra(walk.unit, entries=0, size=0)
            self._worktrees.clear()

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元が使用しない、たどった結果を捨てる（ワークツリーごとの排他は残す）。"""
        with self._lock:
            for walk in list(self._worktrees.values()):
                self._retain(walk, kept)

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つのワークツリーのたどった結果を捨て、合計から減ったバイト数を返却する（排他は残す）。"""
        with self._lock:
            walk = self._worktrees.pop(unit.root)
            return 0 if walk is None else self.ledger.set_extra(walk.unit, entries=0, size=0)

    def _retain(self, walk: WorktreeWalk, kept: Collection[str]) -> None:
        """1 つのワークツリーのたどった結果から、残す配信元以外を除く（`_lock` の中で呼ぶ）。"""
        root = walk.unit.root
        walk.sources.intersection_update(kept)
        # 使用する配信元が残っていない: たどった結果を捨てる
        if not walk.sources:
            self._worktrees.pop(root)
            self.ledger.set_extra(walk.unit, entries=0, size=0)
        # 大きさを数えている配信元のみを除いた: 残る配信元の単位へ大きさを移す
        elif walk.unit.source not in kept:
            self.ledger.set_extra(walk.unit, entries=0, size=0)
            walk.unit = CacheUnit(kind="worktree", source=min(walk.sources), root=root)
            self._record_size(walk)

    def _record_size(self, walk: WorktreeWalk) -> None:
        """たどった結果の大きさを、その単位で台帳に記録する。"""
        size = int(len(walk.files) * WALK_ENTRY_BYTES * RSS_FACTOR)
        self.ledger.set_extra(walk.unit, entries=0, size=size)

    def _load(
        self,
        source_id: str,
        root: Path,
        tables: list[DocumentTable],
        load_walked: LoadWalked,
    ) -> LoadResult:
        """たどった結果を使い回して文書を集め、読み込みを終えてから記録する（排他の中で呼ぶ）。"""
        started = time.monotonic()
        with self._lock:
            walk = self._worktrees.get(root)
        cold = walk is None
        # 初めて読む・フォルダの中のファイルが増減した: たどり直す
        if walk is None or not _folders_fresh(root, walk.folders):
            files, folders = walk_tree(root)
            unit = CacheUnit(kind="worktree", source=source_id, root=root)
            fresh = WorktreeWalk(files=files, folders=folders, collected={}, unit=unit)
            # たどり直し: 前の結果の単位と配信元を引き継ぎ、別の配信元が記録した大きさを台帳に残さない
            if walk is not None:
                with self._lock:
                    fresh.unit, fresh.sources = walk.unit, walk.sources
            walk = fresh
        collected: dict[str, list[str]] = {}
        for table in tables:
            key = table_hash(table)
            if key not in walk.collected:
                walk.collected[key] = list(collect_files(root, table, files=walk.files))
            collected[table.id] = walk.collected[key]
        result = load_walked(walk.files, collected)
        # 読み込みを終えてから記録し、読み込み中のワークツリーを読み込み済みとみなさない
        with self._lock:
            walk.sources.add(source_id)
            # 読み込んでいる間に単位の配信元が捨てられた: 読み込んだ配信元の単位にする
            if walk.unit.source not in walk.sources:
                walk.unit = CacheUnit(kind="worktree", source=source_id, root=root)
            # たどり直しの間に、前の結果の大きさが別の単位へ移された: 置き換える前にその単位から除く
            previous = self._worktrees.get(root)
            if previous is not None and previous.unit != walk.unit:
                self.ledger.set_extra(previous.unit, entries=0, size=0)
            # 上限を超えたら、最も前に使用したワークツリーの記録から捨てる
            for dropped, dropped_walk in self._worktrees.put(root, walk):
                self._worktree_locks.pop(dropped, None)
                self.ledger.set_extra(dropped_walk.unit, entries=0, size=0)
            self._record_size(walk)
        if cold:
            logger.info(
                "ワークツリーを読み込んだ（%s・%s・%.1f 秒）",
                source_id,
                root,
                time.monotonic() - started,
            )
        return result


def _folders_fresh(root: Path, folders: dict[str, int]) -> bool:
    """記録したフォルダの更新日時が全て同じか（無くなったフォルダがあれば `False`）。"""
    for relative, mtime in folders.items():
        try:
            if os.stat(root / relative).st_mtime_ns != mtime:
                return False
        except OSError:
            return False
    return True
