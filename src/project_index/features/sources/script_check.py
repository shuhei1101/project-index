"""配信元の設定の scripts のフォルダの検査。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.history.query import export_paths_at, read_file_at
from project_index.features.sources.config_check import SCRIPT_TABLES
from project_index.shared.child_process import ScriptNotFoundError, check_runnable
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from project_index.features.sources.types import SourceConfig


def check_scripts(config: SourceConfig, *, root: Path) -> list[Violation]:
    """検査・変換・生成の行のコマンドを動かさずに確かめる。"""
    violations: list[Violation] = []
    for table in SCRIPT_TABLES:
        for index, row in enumerate(getattr(config, table)):
            try:
                check_runnable(row.run, cwd=root)
            except ScriptNotFoundError as error:
                violations.append(Violation(path=f"{table}[{index}]", rule=error.reason))
    return violations


def check_scripts_at(config: SourceConfig, root: Path, repo: Path, commit: str) -> list[Violation]:
    """スクリプトのファイルが commit にあるかを、そのリビジョンから取り出したフォルダで確かめる。"""
    prefix = PurePosixPath(root.relative_to(repo).as_posix()) if root.is_relative_to(repo) else None
    folders = _script_folders(config, prefix, repo, commit)
    if not folders:
        with tempfile.TemporaryDirectory() as empty:
            return check_scripts(config, root=Path(empty))
    with export_paths_at(repo, commit, sorted(folders)) as exported:
        return check_scripts(config, root=exported / (prefix or PurePosixPath()).as_posix())


def _script_folders(
    config: SourceConfig, prefix: PurePosixPath | None, repo: Path, commit: str
) -> set[str]:
    """行のコマンドの引数のうち、commit にあるファイルを持つフォルダを集める。"""
    if prefix is None:
        return set()
    # オプション（`-` で始まる）と絶対パスはファイルを指さない
    relatives = [
        (prefix / item).as_posix()
        for table in SCRIPT_TABLES
        for row in getattr(config, table)
        for item in row.run
        if not item.startswith(("-", "/"))
    ]
    return {
        # PoC: フォルダ全体ではなく、指すファイルだけを取り出す
        relative if os.environ.get("POC_STORE") else PurePosixPath(relative).parent.as_posix()
        for relative in relatives
        if read_file_at(repo, commit, relative) is not None
    }
