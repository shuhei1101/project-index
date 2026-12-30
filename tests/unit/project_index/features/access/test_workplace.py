from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.access.workplace import (
    access_of,
    available_sources,
    base_of,
    commit_read_worktree,
    committable_kinds,
    current_source,
    describe_workplace,
    find_worktree,
    outside_readable_sources,
    resolve_worktree_argument,
    write_api_committable_kinds,
)
from project_index.features.sources.types import DirectCommitConfig
from project_index.shared.errors import (
    SourceNotReadableError,
    Violation,
    WorktreeNotMatchedError,
)
from project_index.shared.source_access import SourceAccess

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.types import ServedSource, SourceConfig
    from tests.unit.project_index.conftest import FakeRegistry

WORKTREE_GLOBS = ["/r/.claude/worktrees/*"]


@pytest.fixture
def sample(make_served_source: Callable[..., ServedSource]) -> ServedSource:
    """/r のクローン本体を持つ Git の配信元 sample を返す。"""
    return make_served_source(
        id="sample",
        root=Path("/r"),
        config_files=[Path("/r/project-index.yaml")],
        is_git=True,
        repo_root=Path("/r"),
        scope_write=["/r"],
        worktree_globs=WORKTREE_GLOBS,
    )


def test_find_worktree(sample: ServedSource) -> None:
    """ワークツリーの中のフォルダ（正常系）。"""
    # 実行
    result = find_worktree(sample, Path("/r/.claude/worktrees/x/docs"))
    # 検証
    assert result == Path("/r/.claude/worktrees/x")


def test_find_worktree_when_outside_repo(
    make_served_source: Callable[..., ServedSource],
) -> None:
    """リポジトリの外のワークツリー（正常系）。"""
    # 準備
    source = make_served_source(worktree_globs=["/repo/aituber-develop"])
    # 実行
    result = find_worktree(source, Path("/repo/aituber-develop/src"))
    # 検証
    assert result == Path("/repo/aituber-develop")


def test_find_worktree_when_clone(sample: ServedSource) -> None:
    """クローン本体（正常系）。"""
    # 実行
    result = find_worktree(sample, Path("/r/docs"))
    # 検証
    assert result is None


@pytest.mark.parametrize(
    ("worktree", "expected"),
    [
        pytest.param(Path("/w"), Path("/w/content"), id="worktree"),
        pytest.param(None, Path("/r/content"), id="clone"),
    ],
)
def test_base_of(
    make_served_source: Callable[..., ServedSource],
    worktree: Path | None,
    expected: Path,
) -> None:
    """ワークツリーの同じ場所（正常系）。"""
    # 準備
    source = make_served_source(root=Path("/r/content"), repo_root=Path("/r"))
    # 実行
    result = base_of(source, worktree)
    # 検証
    assert result == expected


def test_access_of_when_write(sample: ServedSource) -> None:
    """読み書き（正常系）。"""
    # 実行
    result = access_of(sample, Path("/r"))
    # 検証
    assert result == "write"


def test_access_of_when_read(make_served_source: Callable[..., ServedSource]) -> None:
    """読み取りだけ（正常系）。"""
    # 準備
    source = make_served_source(scope_read=["/a/**"], scope_write=[])
    # 実行
    result = access_of(source, Path("/a/b"))
    # 検証
    assert result == "read"


def test_access_of_when_worktree(sample: ServedSource) -> None:
    """ワークツリーは配信元のフォルダとみなす（正常系）。"""
    # 実行
    result = access_of(sample, Path("/r/.claude/worktrees/x"))
    # 検証
    assert result == "write"


def test_access_of_when_none(sample: ServedSource) -> None:
    """当たらない（正常系）。"""
    # 実行
    outside = access_of(sample, Path("/other"))
    without_cwd = access_of(sample, None)
    # 検証
    assert outside is None
    assert without_cwd is None


def test_access_of_when_commit(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """直コミットだけを呼べる（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        scope_write=["/r"],
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["rules"])
        ),
        direct_commit_scope=["/local"],
    )
    # 実行
    result = access_of(source, Path("/local"))
    # 検証
    assert result == "commit"


def test_committable_kinds(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """種類ごとの glob が scope に優先する（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["note", "term"])
        ),
        direct_commit_scope=["/local"],
        direct_commit_kinds={"term": ["/other"]},
    )
    # 実行
    result = committable_kinds(source, Path("/local"))
    # 検証
    assert result == frozenset({"note"})


def test_committable_kinds_when_default(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """既定は呼べない（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        scope_write=["/r"],
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["note"])
        ),
    )
    # 実行
    result = committable_kinds(source, Path("/r"))
    # 検証
    assert result == frozenset()


def test_write_api_committable_kinds(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """配信元が許可した種類だけを返す（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["note", "term"])
        ),
        direct_commit_write_api_kinds=["note"],
    )
    # 実行
    result = write_api_committable_kinds(source)
    # 検証
    assert result == frozenset({"note"})


def test_write_api_committable_kinds_when_default(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """既定はどの種類もできない（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["note"])
        ),
        direct_commit_scope=["/local"],
    )
    # 実行
    result = write_api_committable_kinds(source)
    # 検証
    assert result == frozenset()


def test_write_api_committable_kinds_when_problems(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """直コミットだけを断る違反がある配信元は空（異常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"),
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["note"])
        ),
        direct_commit_write_api_kinds=["note"],
        direct_commit_problems=[
            Violation(path="direct_commit.kinds[0]", rule="note は documents[] に無い")
        ],
    )
    # 実行
    result = write_api_committable_kinds(source)
    # 検証
    assert result == frozenset()


@pytest.fixture
def commit_source(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> ServedSource:
    """develop と x のワークツリーを持ち、develop へ直コミットする配信元を返す。"""
    root = git_repo({"project-index.yaml": "name: sample\n"}, branch="master")
    run_git(root, "branch", "develop")
    run_git(root, "branch", "x")
    run_git(root, "worktree", "add", str(root / ".claude" / "worktrees" / "develop"), "develop")
    run_git(root, "worktree", "add", str(root / ".claude" / "worktrees" / "x"), "x")
    return make_served_source(
        root=root,
        config_files=[root / "project-index.yaml"],
        is_git=True,
        repo_root=root,
        worktree_globs=[str(root / ".claude" / "worktrees" / "*")],
        config=make_source_config(
            direct_commit=DirectCommitConfig(branch="develop", kinds=["rules"])
        ),
        direct_commit_scope=["/local"],
    )


def test_commit_read_worktree(commit_source: ServedSource) -> None:
    """既定のブランチのワークツリー（正常系）。"""
    # 実行
    result = commit_read_worktree(commit_source, None, None)
    # 検証
    assert result.resolve() == (commit_source.root / ".claude" / "worktrees" / "develop").resolve()


@pytest.mark.parametrize(
    ("worktree", "ref"),
    [
        pytest.param(".claude/worktrees/x", None, id="other-worktree"),
        pytest.param(None, "master", id="ref"),
    ],
)
def test_commit_read_worktree_when_other(
    worktree: str | None, ref: str | None, commit_source: ServedSource
) -> None:
    """コミットするブランチでないワークツリー・ref（異常系）。"""
    # 準備
    path = None if worktree is None else str(commit_source.root / worktree)
    # 実行・検証
    with pytest.raises(SourceNotReadableError, match="コミットするブランチのワークツリーだけ"):
        commit_read_worktree(commit_source, path, ref)


@pytest.mark.parametrize(
    "worktree",
    [
        pytest.param("bug/foo", id="relative"),
        pytest.param("{root}/.claude/worktrees/x/nope", id="missing"),
        pytest.param("{root}", id="clone"),
    ],
)
def test_commit_read_worktree_when_invalid(
    worktree: str, commit_source: ServedSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    """絶対パスでない・存在しない・ワークツリーに該当しない worktree（異常系）。"""
    # 準備
    monkeypatch.chdir(commit_source.root / ".claude" / "worktrees" / "develop")
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError, match="worktree"):
        commit_read_worktree(commit_source, worktree.format(root=commit_source.root), None)


@pytest.fixture
def cloned(tmp_path: Path, make_served_source: Callable[..., ServedSource]) -> ServedSource:
    """実在するワークツリー x（中に `docs/a.yaml`）を持つ Git の配信元 sample を返す。"""
    docs = tmp_path / ".claude" / "worktrees" / "x" / "docs"
    docs.mkdir(parents=True)
    (docs / "a.yaml").write_text("id: a\n", encoding="utf-8")
    return make_served_source(
        id="sample",
        root=tmp_path,
        is_git=True,
        repo_root=tmp_path,
        worktree_globs=[str(tmp_path / ".claude" / "worktrees" / "*")],
    )


@pytest.mark.parametrize(
    "worktree",
    [
        pytest.param("{root}/.claude/worktrees/x", id="worktree"),
        pytest.param("{root}/.claude/worktrees/x/docs", id="folder"),
        pytest.param("{root}/.claude/worktrees/x/docs/a.yaml", id="file"),
    ],
)
def test_resolve_worktree_argument(worktree: str, cloned: ServedSource) -> None:
    """実在するワークツリーと、その中のパス（正常系）。"""
    # 実行
    result = resolve_worktree_argument(cloned, worktree.format(root=cloned.root))
    # 検証
    assert result == cloned.root / ".claude" / "worktrees" / "x"


@pytest.mark.parametrize(
    ("worktree", "message"),
    [
        pytest.param("docs", "絶対パスではありません", id="relative"),
        pytest.param("~/x", "絶対パスではありません", id="home"),
        pytest.param("~nouser_zz/x", "絶対パスではありません", id="unknown-user-home"),
        pytest.param("", "絶対パスではありません", id="empty"),
        pytest.param("{root}/.claude/worktrees/x/nope", "存在しません", id="missing-in-worktree"),
        pytest.param("{root}/.claude/worktrees/none", "存在しません", id="missing-worktree"),
        pytest.param("{root}", "ワークツリーに該当しません", id="clone"),
    ],
)
def test_resolve_worktree_argument_when_invalid(
    worktree: str, message: str, cloned: ServedSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    """該当しない条件と、絶対パスでの指定を案内する（異常系）。"""
    # 準備
    given = worktree.format(root=cloned.root)
    monkeypatch.chdir(cloned.root / ".claude" / "worktrees" / "x")
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError, match=message) as exc_info:
        resolve_worktree_argument(cloned, given)
    assert exc_info.value.given == given
    assert exc_info.value.patterns == cloned.worktree_globs
    assert exc_info.value.next_steps == [
        "describe(source: sample) が返却する worktrees の絶対パスを指定してください"
    ]


def test_current_source(make_served_source: Callable[..., ServedSource]) -> None:
    """一番深い配信元（正常系）。"""
    # 準備
    shallow = make_served_source(id="a", root=Path("/r"))
    deep = make_served_source(id="b", root=Path("/r/tmp/ws"))
    # 実行
    result = current_source([shallow, deep], Path("/r/tmp/ws/x"))
    # 検証
    assert result == (deep, None)


def test_current_source_when_worktree(sample: ServedSource) -> None:
    """ワークツリーの中（正常系）。"""
    # 実行
    result = current_source([sample], Path("/r/.claude/worktrees/x/docs"))
    # 検証
    assert result == (sample, Path("/r/.claude/worktrees/x"))


def test_current_source_when_none(sample: ServedSource) -> None:
    """どの配信元の中でもない（正常系）。"""
    # 実行
    result = current_source([sample], Path("/other"))
    # 検証
    assert result is None


def test_available_sources(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """権限と作業中を付ける（正常系）。"""
    # 準備
    sample = make_served_source(
        id="sample",
        root=Path("/w/sample"),
        scope_write=["/w/sample"],
        config=make_source_config(description="サンプル"),
    )
    notes = make_served_source(
        id="notes",
        root=Path("/w/notes"),
        scope_read=["/w/sample"],
        scope_write=[],
        config=make_source_config(description="メモ"),
    )
    other = make_served_source(
        id="other", root=Path("/w/other"), scope_read=["/zzz"], scope_write=[]
    )
    registry = make_registry(sample, notes, other)
    # 実行
    result = available_sources("/w/sample", registry=registry)
    # 検証
    assert result == [
        SourceAccess(source_id="sample", access="write", current=True, description="サンプル"),
        SourceAccess(source_id="notes", access="read", current=False, description="メモ"),
    ]


def test_available_sources_when_no_cwd(
    sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """作業場所が無い（正常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行
    result = available_sources(None, registry=registry)
    # 検証
    assert result == []


def test_outside_readable_sources(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """scope に当たらず outside_read が真の配信元だけを並べる（正常系）。"""
    # 準備
    sample = make_served_source(id="sample", root=Path("/w/sample"), scope_write=["/w/sample"])
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=["/w/sample"], scope_write=[]
    )
    other = make_served_source(
        id="other", root=Path("/w/other"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    closed = make_served_source(
        id="closed", root=Path("/w/closed"), scope_read=["/yyy"], scope_write=[], outside_read=False
    )
    registry = make_registry(sample, notes, other, closed)
    # 実行
    result = outside_readable_sources("/w/sample", registry=registry)
    # 検証
    assert [item.id for item in result] == ["other"]


def test_outside_readable_sources_when_no_cwd(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """作業場所が無い（正常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/w/other"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    # 実行
    result = outside_readable_sources(None, registry=make_registry(other))
    # 検証
    assert [item.id for item in result] == ["other"]


def test_describe_workplace(
    sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """ワークツリーの中（正常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行
    result = describe_workplace("/r/.claude/worktrees/x/docs", registry=registry)
    # 検証
    assert result.source_id == "sample"
    assert result.worktree == Path("/r/.claude/worktrees/x")


def test_current_source_when_paths_base_set(
    make_served_source: Callable[..., ServedSource],
) -> None:
    """基準のフォルダが上でも設定ファイルのフォルダで判定する（正常系）。"""
    # 準備
    brain = make_served_source(
        id="brain", root=Path("/r"), config_dir=PurePosixPath("content/node-docs/brain")
    )
    repo = make_served_source(id="repo", root=Path("/r"))
    # 実行
    result = current_source([brain, repo], Path("/r"))
    # 検証
    assert result == (repo, None)


def test_outside_readable_sources_when_builtin(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """組み込みの配信元も並べる（正常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/w/other"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    builtin = make_served_source(
        id="project-index",
        root=Path("/clone"),
        scope_read=[],
        scope_write=[],
        outside_read=True,
        builtin=True,
    )
    registry = make_registry(other)
    registry._builtin = builtin
    # 実行
    result = outside_readable_sources("/w/sample", registry=registry)
    # 検証
    assert [item.id for item in result] == ["other", "project-index"]
