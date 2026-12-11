from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.sources.types import DirectCommitConfig
from project_index.features.write.commit_plan import (
    CommitPlan,
    DirtyFiles,
    changed_paths,
    check_clean,
    resolve_commit_plan,
    snapshot_dirty,
)
from project_index.features.write.types import CommitSpec
from project_index.shared.commit_errors import (
    BranchNotAllowedError,
    CommitWorktreeNotFoundError,
    DirectCommitNotConfiguredError,
    UncommittedChangesError,
)
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.types import ServedSource, SourceConfig


@dataclass(frozen=True)
class Remote:
    """テスト用のベアリポジトリと、develop・data のワークツリーを持つクローン。"""

    bare: Path
    clone: Path
    develop: Path
    data: Path


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """コミットの作成者と、端末の git の設定を読まないことを決める。"""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "tester")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "tester@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "tester")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "tester@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


@pytest.fixture
def remote(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
) -> Remote:
    """ベアリポジトリ・クローン本体（master）・develop と data のワークツリーを作る。"""
    bare = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--bare", "-b", "master", str(bare))
    clone = git_repo(
        {"docs/a.yaml": "id: a\n", "memo.txt": "memo\n"}, name="clone", branch="master"
    )
    run_git(clone, "remote", "add", "origin", str(bare))
    run_git(clone, "branch", "develop")
    run_git(clone, "branch", "data")
    run_git(clone, "push", "origin", "master", "develop", "data")
    develop = clone / ".claude" / "worktrees" / "develop"
    data = clone / ".claude" / "worktrees" / "data"
    run_git(clone, "worktree", "add", str(develop), "develop")
    run_git(clone, "worktree", "add", str(data), "data")
    run_git(develop, "branch", "--set-upstream-to=origin/develop")
    run_git(data, "branch", "--set-upstream-to=origin/data")
    return Remote(bare=bare, clone=clone, develop=develop, data=data)


@pytest.fixture
def plan(remote: Remote) -> CommitPlan:
    """develop へ直コミットする計画を返す。"""
    return CommitPlan(
        source_id="sample",
        branch="develop",
        worktree=remote.develop,
        repo=remote.clone / ".git",
        message="docs: note を追加する",
        base=remote.develop,
    )


@pytest.fixture
def direct_source(
    remote: Remote,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> Callable[..., ServedSource]:
    """クローンを配信元にした直コミットの配信元を作る関数を返す。"""

    def _make(**overrides: object) -> ServedSource:
        config = make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", branches=["data"], kinds=["rules"])
        )
        values: dict[str, object] = {
            "root": remote.clone,
            "config": config,
            "is_git": True,
            "repo_root": remote.clone,
            "worktree_globs": [str(remote.clone / ".claude" / "worktrees" / "*")],
            "storage": "git",
        }
        values.update(overrides)
        return make_served_source(**values)

    return _make


def test_resolve_commit_plan(remote: Remote, direct_source: Callable[..., ServedSource]) -> None:
    """既定のブランチと上書きしたブランチ（正常系）。"""
    # 準備
    source = direct_source()
    # 実行
    default = resolve_commit_plan(source, CommitSpec(message="m"))
    overridden = resolve_commit_plan(source, CommitSpec(message="m", branch="data"))
    # 検証
    assert default.branch == "develop"
    assert default.worktree.resolve() == remote.develop.resolve()
    assert default.repo.resolve() == (remote.clone / ".git").resolve()
    assert overridden.branch == "data"
    assert overridden.worktree.resolve() == remote.data.resolve()
    assert overridden.repo.resolve() == (remote.clone / ".git").resolve()


def _without_config(make_config: Callable[..., SourceConfig]) -> dict[str, object]:
    """直コミットの設定を持たない配信元の値。"""
    return {"config": make_config(direct_commit=None)}


def _disk_storage(_make_config: Callable[..., SourceConfig]) -> dict[str, object]:
    """disk の配信元の値。"""
    return {"storage": "disk"}


def _with_problems(_make_config: Callable[..., SourceConfig]) -> dict[str, object]:
    """許可する種類の欠けを持つ配信元の値。"""
    return {
        "direct_commit_problems": [Violation(path="direct_commit.kinds[1]", rule="meme は無い")]
    }


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(_without_config, id="absent"),
        pytest.param(_disk_storage, id="disk"),
        pytest.param(_with_problems, id="problems"),
    ],
)
def test_resolve_commit_plan_when_not_configured(
    overrides: Callable[[Callable[..., SourceConfig]], dict[str, object]],
    direct_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """設定が無い・disk・種類の欠け（異常系）。"""
    # 準備
    source = direct_source(**overrides(make_source_config))
    # 実行・検証
    with pytest.raises(DirectCommitNotConfiguredError, match="直コミット"):
        resolve_commit_plan(source, CommitSpec(message="m"))


def test_resolve_commit_plan_when_branch_not_allowed(
    direct_source: Callable[..., ServedSource],
) -> None:
    """上書きできないブランチ（異常系）。"""
    # 準備
    source = direct_source()
    # 実行・検証
    with pytest.raises(BranchNotAllowedError, match="master"):
        resolve_commit_plan(source, CommitSpec(message="m", branch="master"))


def test_resolve_commit_plan_when_worktree_missing(
    direct_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """ワークツリーの無いブランチ（異常系）。"""
    # 準備
    source = direct_source(
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="main", branches=[], kinds=["rules"])
        )
    )
    # 実行・検証
    with pytest.raises(CommitWorktreeNotFoundError, match="main"):
        resolve_commit_plan(source, CommitSpec(message="m"))


def test_snapshot_dirty(remote: Remote, plan: CommitPlan) -> None:
    """書き換えたファイルと追跡していないファイル（正常系）。"""
    # 準備
    (remote.develop / "memo.txt").write_text("changed\n", encoding="utf-8")
    (remote.develop / "new.txt").write_text("new\n", encoding="utf-8")
    # 実行
    result = snapshot_dirty(plan)
    # 検証
    assert sorted(result.hashes) == ["memo.txt", "new.txt"]
    assert None not in result.hashes.values()


def test_check_clean_when_dirty() -> None:
    """書き込むファイルが控えにある（異常系）。"""
    # 準備
    dirty = DirtyFiles(hashes={"docs/n1.yaml": "abc"})
    # 実行・検証
    with pytest.raises(UncommittedChangesError, match=r"docs/n1\.yaml"):
        check_clean(dirty, ["docs/n1.yaml", "docs/n2.yaml"])


def test_changed_paths(remote: Remote, plan: CommitPlan) -> None:
    """配信元のフォルダの配下の差だけ（正常系）。"""
    # 準備
    before = snapshot_dirty(plan)
    note = remote.develop / "docs" / "n1.yaml"
    note.write_text("id: n1\n", encoding="utf-8")
    (remote.develop / "docs" / "index.md").write_text("# 一覧\n", encoding="utf-8")
    outside = remote.develop / ".claude" / "tmp.txt"
    outside.parent.mkdir(parents=True)
    outside.write_text("tmp\n", encoding="utf-8")
    scoped = CommitPlan(
        source_id=plan.source_id,
        branch=plan.branch,
        worktree=plan.worktree,
        repo=plan.repo,
        message=plan.message,
        base=remote.develop / "docs",
    )
    # 実行
    written, unknown = changed_paths(scoped, before, [note])
    # 検証
    assert sorted(written) == ["docs/index.md", "docs/n1.yaml"]
    assert unknown == []


def test_changed_paths_when_dirty_changed(remote: Remote, plan: CommitPlan) -> None:
    """見分けられないパス（正常系）。"""
    # 準備
    index = remote.develop / "docs" / "index.md"
    index.write_text("# 前\n", encoding="utf-8")
    before = snapshot_dirty(plan)
    index.write_text("# 後\n", encoding="utf-8")
    # 実行
    written, unknown = changed_paths(plan, before, [])
    # 検証
    assert written == []
    assert unknown == ["docs/index.md"]
