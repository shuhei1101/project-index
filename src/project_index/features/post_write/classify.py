"""書き込んだ 1 つのパスの、管理用の YAML の範囲と行の有無の判定（親のフォルダのみから決める）。"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.documents.indexable import is_walked
from project_index.features.documents.loader import unindexed_files
from project_index.features.post_write.types import Notice
from project_index.integrations.git import is_ignored
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import load_yaml

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.post_write.types import JudgeTask
    from project_index.features.sources.types import DocumentTable


def classify_path(task: JudgeTask) -> Notice | None:
    """1 つのパスが通知の対象なら、促す修正と管理用の YAML を返却する。"""
    # 中をたどるファイルの列挙の対象でないパスは、範囲のファイルにならない
    if not is_walked(task.relative):
        return None
    files = _files_in_parents(task.base, task.relative)
    if files is None:
        return None
    index_tables = [
        table
        for table in task.documents
        if table.records is not None and table.body_file is not None
    ]
    # 配信元の設定と管理用の YAML そのものは通知しない
    if task.relative in task.config_paths or any(
        table.matches(task.relative) for table in index_tables
    ):
        return None
    found = _range_of(task, index_tables, files)
    # どの範囲にも入らない（YAML の文書・documents[].paths に該当しないファイル）
    if found is None:
        return None
    # Git の配信元のみ、Git が無視するパスを除外する（書き込んだパスのみを問い合わせる）
    if task.is_git and is_ignored(task.base / task.relative, task.base):
        return None
    table, index_path = found
    has_row = _has_row(task.base, index_path, table, task.relative)
    return Notice(
        path=task.path,
        source=task.source,
        action="update_row" if has_row else "add_row",
        files_yaml=index_path,
    )


def _files_in_parents(base: Path, relative: str) -> list[str] | None:
    """配信元の直下から親のフォルダまでの、各フォルダの直下のファイルを `base` からのパスで返す。

    親のフォルダのどれかがシンボリックリンクか、開けないなら `None` を返す。
    """
    files: list[str] = []
    # `PurePath.parents` は深い順で、最後が `.`（配信元の直下）
    for folder in reversed(Path(relative).parents):
        target = base / folder
        # 中をたどるファイルの列挙は、シンボリックリンクのフォルダに入らない
        if folder.name and target.is_symlink():
            return None
        try:
            with os.scandir(target) as entries:
                names = [entry.name for entry in entries if not entry.is_dir()]
        except OSError:
            return None
        files += [path for name in names if is_walked(path := (folder / name).as_posix())]
    return files


def _range_of(
    task: JudgeTask, index_tables: Sequence[DocumentTable], files: Sequence[str]
) -> tuple[DocumentTable, str] | None:
    """相対パスを範囲に持つ管理用の YAML を、深いフォルダから順に探して返す。"""
    candidates = [(table, path) for table in index_tables for path in files if table.matches(path)]
    index_dirs = {posixpath.dirname(path) for _, path in candidates}
    # `files` は親のフォルダの直下のみのため、候補は全て相対パスを配下に持つ
    for table, index_path in sorted(candidates, key=lambda item: item[1].count("/"), reverse=True):
        in_range = unindexed_files(
            task.base,
            index_path,
            (),
            table,
            files=[task.relative],
            others=[other for other in task.documents if other.id != table.id],
            nested_dirs=_deeper_dirs(posixpath.dirname(index_path), index_dirs),
        )
        if in_range:
            return table, index_path
    return None


def _deeper_dirs(start: str, index_dirs: set[str]) -> list[str]:
    """`start`（配信元の直下は空文字）より深いフォルダにある、管理用の YAML のフォルダを返す。"""
    prefix = f"{start}/" if start else ""
    return [folder for folder in index_dirs if folder != start and folder.startswith(prefix)]


def _has_row(base: Path, index_path: str, table: DocumentTable, relative: str) -> bool:
    """管理用の YAML の要素に、相対パスのファイルを指す行があるか。"""
    data = load_yaml((base / index_path).read_text(encoding="utf-8"))
    if not is_dict(data) or table.records is None or table.body_file is None:
        return False
    records = data.get(table.records)
    if not is_list(records):
        return False
    # 要素のパスは管理用の YAML のフォルダからのパス
    start = posixpath.dirname(index_path)
    expected = posixpath.relpath(relative, start) if start else relative
    return any(is_dict(record) and record.get(table.body_file) == expected for record in records)
