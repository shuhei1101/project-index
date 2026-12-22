"""Git の配信元のファイルの日時のキャッシュ。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from project_index.features.documents.budget import DATES_ENTRY_BYTES
from project_index.features.history.query import file_dates
from project_index.integrations.git import GitError, run_git

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.history.types import FileDates


class FileDatesCache:
    """作業ツリー・commit・配信元の直下ごとに、ファイルの日時を持つ。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # (作業ツリー, commit, 配信元の直下の repo_root からのパス) → 配信元の直下からのパス → 日時
        self._dates: dict[tuple[Path, str, str], dict[str, FileDates]] = {}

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
        with self._lock:
            cached = self._dates.get(key)
        if cached is None:
            raw = file_dates(work_root, commit=commit)
            cached = {
                path if prefix == "." else path.removeprefix(f"{prefix}/"): dates
                for path, dates in raw.items()
                if prefix == "." or path.startswith(f"{prefix}/")
            }
            with self._lock:
                self._dates[key] = cached
        return cached

    def sizes(self) -> dict[tuple[Path, str, str], int]:
        """PoC: キーごとの大きさの見積もり。"""
        with self._lock:
            return {key: len(value) * DATES_ENTRY_BYTES for key, value in self._dates.items()}

    def drop(self, key: tuple[Path, str, str]) -> None:
        """PoC: 1 つの commit の日時を破棄する。"""
        with self._lock:
            self._dates.pop(key, None)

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
        with self._lock:
            cached = self._dates.get((work_root, revision, prefix))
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
            self._dates.clear()
