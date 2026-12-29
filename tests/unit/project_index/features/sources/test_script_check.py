from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.history import query as query_module
from project_index.features.sources import script_check as script_check_module
from project_index.features.sources.script_check import check_scripts, check_scripts_at
from project_index.features.sources.types import (
    ScriptEntry,
    SourceConfig,
)
from project_index.integrations.git import GitError
from tests.unit.project_index.conftest import git_timeout

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_check_scripts(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """全て実行できる（正常系）。"""
    # 準備
    write_files(tmp_path, {"scripts/c.py": "print('x')\n"})
    config = make_source_config(converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])])
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert result == []


def test_check_scripts_when_missing(
    tmp_path: Path, make_source_config: Callable[..., SourceConfig]
) -> None:
    """スクリプトが無い（正常系）。"""
    # 準備
    config = make_source_config(
        converters=[ScriptEntry(id="c", run=["python3", "scripts/none.py"])]
    )
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert [v.path for v in result] == ["converters[0]"]
    assert "scripts/none.py" in result[0].rule


def test_check_scripts_at(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """commit にあるスクリプトのみを有りとする（正常系）。"""
    # 準備
    root = git_repo({"scripts/c.py": "print('x')\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"scripts/new.py": "print('y')\n"})
    config = make_source_config(
        converters=[
            ScriptEntry(id="c", run=["python3", "scripts/c.py"]),
            ScriptEntry(id="new", run=["python3", "scripts/new.py"]),
        ]
    )
    exports: list[object] = []
    real = query_module.export_paths_at

    def recording(*args: object) -> object:
        exports.append(args)
        return real(*args)  # pyright: ignore[reportArgumentType]

    for module in (query_module, script_check_module):
        monkeypatch.setattr(module, "export_paths_at", recording, raising=False)
    # 実行
    result = check_scripts_at(config, root, root, head)
    # 検証
    assert [violation.path for violation in result] == ["converters[1]"]
    assert exports == []


def test_check_scripts_at_when_symlink(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """リンク先が commit にあれば有りとする（正常系）。"""
    # 準備
    root = git_repo({"scripts/a.py": "print('x')\n"})
    (root / "scripts" / "ok.py").symlink_to("a.py")
    (root / "scripts" / "broken.py").symlink_to("none.py")
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "links")
    head = run_git(root, "rev-parse", "HEAD").strip()
    config = make_source_config(
        converters=[
            ScriptEntry(id="ok", run=["python3", "scripts/ok.py"]),
            ScriptEntry(id="broken", run=["python3", "scripts/broken.py"]),
        ]
    )
    # 実行
    result = check_scripts_at(config, root, root, head)
    # 検証
    assert [violation.path for violation in result] == ["converters[1]"]


def test_check_scripts_at_when_temporary(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """時間切れをスクリプトが無い違反にしない（異常系）。"""
    # 準備
    root = git_repo({"scripts/c.py": "print('x')\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()
    config = make_source_config(
        converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])],
    )

    def timed_out(*_args: object) -> object:
        error = git_timeout("ls-tree")
        raise error

    monkeypatch.setattr(script_check_module, "file_entry", timed_out)
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        check_scripts_at(config, root, root, head)
