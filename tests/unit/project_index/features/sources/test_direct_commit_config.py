from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.sources import direct_commit_config as direct_commit_config_module
from project_index.features.sources.direct_commit_config import (
    direct_commit_checks,
    source_worktree_branches,
)
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ServedSource,
    SourceConfig,
)
from project_index.integrations.git import GitError
from tests.unit.project_index.conftest import git_timeout

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_direct_commit_checks(make_source_config: Callable[..., SourceConfig]) -> None:
    """違反と警告を分ける（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note", "meme"]),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"master"}, terminal_kinds=["rule"]
    )
    # 検証
    assert [item.path for item in violations] == ["direct_commit.kinds[1]"]
    assert [item.path for item in warnings] == [
        "direct_commit.branch",
        "sources[].direct_commit.kinds.rule",
    ]


def test_direct_commit_checks_when_absent(make_source_config: Callable[..., SourceConfig]) -> None:
    """設定が無い（正常系）。"""
    # 準備
    config = make_source_config(direct_commit=None)
    # 実行
    result = direct_commit_checks(config, worktree_branches=set(), terminal_kinds=["rule"])
    # 検証
    assert result == ([], [])


def test_direct_commit_checks_when_write_api_kinds(
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """書き込みの API の種類も配信元の種類と照らす（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note"]),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"develop"}, terminal_write_api_kinds=["note", "rule"]
    )
    # 検証
    assert violations == []
    assert [item.path for item in warnings] == ["sources[].direct_commit.write_api_kinds[1]"]


def test_direct_commit_checks_when_write_api_config(
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """配信元の設定で許可していない配信元の端末の許可を警告する（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note"], config=False),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"develop"}, terminal_write_api_config=True
    )
    # 検証
    assert violations == []
    assert [item.path for item in warnings] == ["sources[].direct_commit.write_api_config"]


def test_source_worktree_branches(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """worktrees に該当するワークツリーだけ（正常系）。"""
    # 準備
    root = git_repo({"project-index.yaml": "name: sample\n"}, branch="master")
    run_git(
        root, "worktree", "add", "-b", "develop", str(root / ".claude" / "worktrees" / "develop")
    )
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        worktree_globs=[str(root / ".claude" / "worktrees" / "*")],
    )
    # 実行
    result = source_worktree_branches(source)
    # 検証
    assert result == {"develop"}


def test_source_worktree_branches_when_temporary(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """時間切れをワークツリーが無い結果にしない（異常系）。"""
    # 準備
    source = make_served_source(root=tmp_path, is_git=True, repo_root=tmp_path)

    def timed_out(_repo: object) -> object:
        error = git_timeout("worktree", "list")
        raise error

    monkeypatch.setattr(direct_commit_config_module, "worktree_heads", timed_out)
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        source_worktree_branches(source)
