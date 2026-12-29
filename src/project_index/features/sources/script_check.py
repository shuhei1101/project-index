"""配信元の設定の scripts のフォルダの検査。"""

from __future__ import annotations

import posixpath
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from project_index.features.history.query import file_entry, read_file_at
from project_index.features.history.types import SYMLINK_MODE
from project_index.features.sources.config_check import SCRIPT_TABLES
from project_index.integrations.git import GitError
from project_index.shared.child_process import ScriptNotFoundError, check_runnable
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from project_index.features.sources.types import ScriptEntry, SourceConfig

# シンボリックリンクを解く回数の上限（Linux のパスの解決と同じ）
LINK_DEPTH_MAX = 40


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
    """スクリプトのファイルが commit にあるかを、行のコマンドが指すファイルのみで確かめる。"""
    prefix = PurePosixPath(root.relative_to(repo).as_posix()) if root.is_relative_to(repo) else None
    with tempfile.TemporaryDirectory() as directory:
        if prefix is None:
            return check_scripts(config, root=Path(directory))
        base = Path(directory) / prefix
        base.mkdir(parents=True, exist_ok=True)
        # 有無のみを確かめるため、commit にあるファイルは空のファイルにする（内容は取り出さない）
        for relative in _script_paths(config, prefix):
            kind = _entry_kind(repo, commit, relative)
            target = Path(directory) / relative
            if kind == "tree":
                target.mkdir(parents=True, exist_ok=True)
            elif kind == "blob" and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
        return check_scripts(config, root=base)


def _script_paths(config: SourceConfig, prefix: PurePosixPath) -> list[str]:
    """行のコマンドの引数のうち、ファイルを指しうるものを `repo` からのパスで集める。"""
    paths: set[str] = set()
    for table in SCRIPT_TABLES:
        rows = cast("list[ScriptEntry]", getattr(config, table))
        # オプション（`-` で始まる）と絶対パスはファイルを指さない
        items = [item for row in rows for item in row.run if not item.startswith(("-", "/"))]
        paths.update(posixpath.normpath((prefix / item).as_posix()) for item in items)
    # リポジトリの外を指すパスは commit に無い
    return sorted(path for path in paths if path != ".." and not path.startswith("../"))


def _entry_kind(repo: Path, commit: str, path: str) -> str | None:
    """commit のパスの種類を、シンボリックリンクを解いて返却する（無ければ `None`）。"""
    # 循環するリンクで止まらなくならないよう、解く回数に上限を付ける
    for _ in range(LINK_DEPTH_MAX):
        try:
            entry = file_entry(repo, commit, path)
        except GitError as error:
            # 一時的な失敗は、無いスクリプトと区別する
            if error.temporary:
                raise
            return None
        if entry is None or entry.mode != SYMLINK_MODE:
            return None if entry is None else entry.kind
        link = read_file_at(repo, commit, path)
        if link is None:
            return None
        path = posixpath.normpath(posixpath.join(posixpath.dirname(path), link))
    return None
