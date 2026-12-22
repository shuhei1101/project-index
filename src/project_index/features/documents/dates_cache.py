"""Git の配信元のファイルの日時のキャッシュ。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import (
    DATE_ENTRY_BYTES,
    RSS_FACTOR,
    CacheUnit,
)
from project_index.features.history.query import file_dates
from project_index.integrations.git import GitError, run_git

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.documents.types import Document
    from project_index.features.history.types import FileDates

# (配信元の直下からのパス, 日時) のパスの順の並び
type DateStamps = tuple[tuple[str, FileDates | None], ...]


def date_stamps(
    path: str, documents: Sequence[Document], dates: dict[str, FileDates]
) -> DateStamps:
    """ファイルと、文書が指す本文のファイルの (パス, 日時) を、パスの順に返却する。"""
    paths = {path} | {d.body_path for d in documents if d.body_path is not None}
    return tuple((item, dates.get(item)) for item in sorted(paths))


class FileDatesCache:
    """作業ツリー・commit・配信元の直下ごとに、ファイルの日時を持つ。"""

    def __init__(self, ledger: CacheLedger) -> None:
        self.ledger = ledger
        self._lock = threading.Lock()
        # (作業ツリー, commit, 配信元の直下の repo_root からのパス) → 保持している単位と、配信元の直下からのパス → 日時
        self._dates: dict[tuple[Path, str, str], tuple[CacheUnit, dict[str, FileDates]]] = {}

    def dates(self, target: Target, revision: str | None) -> dict[str, FileDates]:
        """Git の配信元のファイルの日時を、配信元の直下からのパスで返却する。"""
        source = target.source
        if not source.is_git:
            return {}
        repo_root = source.repo_root or source.root
        work_root = target.worktree or repo_root
        if revision is not None:
            commit = revision
        else:
            try:
                output = run_git(["rev-parse", "HEAD"], cwd=work_root)
            except GitError:
                # commit がまだ 1 つも無いリポジトリ
                return {}
            commit = (output if isinstance(output, str) else output.decode("utf-8")).strip()
        prefix = source.root.relative_to(repo_root).as_posix()
        key = (work_root, commit, prefix)
        cached = self._cached(key)
        if cached is None:
            raw = file_dates(work_root, commit=commit)
            cached = {
                path if prefix == "." else path.removeprefix(f"{prefix}/"): dates
                for path, dates in raw.items()
                if prefix == "." or path.startswith(f"{prefix}/")
            }
            unit = CacheUnit(
                kind="dates", source=source.id, root=work_root, key=f"{commit}:{prefix}"
            )
            with self._lock:
                self._drop(key)
                self._dates[key] = (unit, cached)
                self.ledger.set_extra(
                    unit,
                    entries=len(cached),
                    size=int(len(cached) * DATE_ENTRY_BYTES * RSS_FACTOR),
                )
                self.ledger.use(unit)
        return cached

    def path_dates(
        self, target: Target, revision: str, paths: Sequence[str]
    ) -> dict[str, FileDates]:
        """指定したパスのファイルの日時のみを、配信元の直下からのパスで返却する（全履歴を計算しない）。"""
        source = target.source
        # Git でない配信元・パスが無い: 日時を持たない
        if not source.is_git or not paths:
            return {}
        repo_root = source.repo_root or source.root
        work_root = target.worktree or repo_root
        prefix = source.root.relative_to(repo_root).as_posix()
        cached = self._cached((work_root, revision, prefix))
        # commit の全てのファイルの日時を保持している: そこから取り出す
        if cached is not None:
            return {path: cached[path] for path in paths if path in cached}
        # 保持していない: 指定したパスに絞って求める（保持はしない）
        raw = file_dates(
            work_root,
            commit=revision,
            pathspec=[path if prefix == "." else f"{prefix}/{path}" for path in paths],
        )
        return {
            path if prefix == "." else path.removeprefix(f"{prefix}/"): dates
            for path, dates in raw.items()
        }

    def clear(self) -> None:
        """全ての日時を捨てる。"""
        with self._lock:
            for key in list(self._dates):
                self._drop(key)

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの commit のファイルの日時を捨て、合計から減ったバイト数を返却する。"""
        commit, _, prefix = unit.key.partition(":")
        with self._lock:
            return self._drop((unit.root, commit, prefix))

    def _cached(self, key: tuple[Path, str, str]) -> dict[str, FileDates] | None:
        """保持している日時を返却し、その単位を最後に使用したものにする（無ければ `None`）。"""
        with self._lock:
            entry = self._dates.get(key)
            if entry is None:
                return None
            unit, dates = entry
            self.ledger.use(unit)
            return dates

    def _drop(self, key: tuple[Path, str, str]) -> int:
        """1 つのキーの日時を捨て、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        entry = self._dates.pop(key, None)
        return 0 if entry is None else self.ledger.set_extra(entry[0], entries=0, size=0)
