from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.access import service as service_module
from project_index.features.access.service import (
    access_of,
    available_sources,
    base_of,
    commit_read_worktree,
    committable_kinds,
    current_source,
    describe_workplace,
    find_worktree,
    outside_readable_sources,
    resolve_read_targets,
    resolve_write_target,
    write_api_committable_kinds,
)
from project_index.features.history.types import ResolvedRef
from project_index.features.sources.types import DirectCommitConfig, DocumentTable
from project_index.shared.errors import (
    InvalidArgumentError,
    RefNotFoundError,
    SourceNotReadableError,
    SourceNotWritableError,
    TargetIsCloneError,
    ValidationFailedError,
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


def test_resolve_read_targets(
    sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """作業中の配信元は作業ツリーを読む（正常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行
    result = resolve_read_targets(registry=registry, cwd="/r")
    # 検証
    assert len(result) == 1
    assert result[0].source is sample
    assert result[0].ref is None
    assert result[0].base == Path("/r")


RESOLVED_COMMIT = "0123456789abcdef0123456789abcdef01234567"


def test_resolve_read_targets_when_other_source(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """作業中でない Git の配信元は既定のリビジョン（正常系）。"""
    # 準備
    notes = make_served_source(
        id="notes",
        root=Path("/n"),
        is_git=True,
        repo_root=Path("/n"),
        scope_read=["/r"],
        scope_write=[],
    )
    registry = make_registry(sample, notes)
    calls: list[tuple[Path, str, str]] = []

    def fake_resolve_ref(repo_root: Path, ref: str, *, date_base: str, **_: object) -> ResolvedRef:
        calls.append((repo_root, ref, date_base))
        return ResolvedRef(
            input=ref,
            commit=RESOLVED_COMMIT,
            date=datetime.fromisoformat("2026-10-01T12:00:00+09:00"),
        )

    monkeypatch.setattr(service_module, "resolve_ref", fake_resolve_ref, raising=False)
    # 実行
    result = resolve_read_targets(registry=registry, source="notes", cwd="/r")
    # 検証
    assert result[0].ref == "develop"
    assert result[0].commit == RESOLVED_COMMIT
    assert calls == [(Path("/n"), "develop", "develop")]


def test_resolve_read_targets_when_ref_not_found(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解けない ref（異常系）。"""
    # 準備
    notes = make_served_source(
        id="notes",
        root=Path("/n"),
        is_git=True,
        repo_root=Path("/n"),
        scope_read=["/r"],
        scope_write=[],
    )
    registry = make_registry(sample, notes)

    def fake_resolve_ref(repo_root: Path, ref: str, *, date_base: str, **_: object) -> ResolvedRef:
        raise RefNotFoundError(
            message=f"ref={ref} を commit に解決できません", argument="ref", value=ref
        )

    monkeypatch.setattr(service_module, "resolve_ref", fake_resolve_ref, raising=False)
    # 実行・検証
    with pytest.raises(RefNotFoundError):
        resolve_read_targets(registry=registry, source="notes", ref="nope", cwd="/r")


def test_resolve_read_targets_when_worktree_cwd(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの中から読む（正常系）。"""
    # 準備
    source = make_served_source(
        id="sample",
        root=Path("/r/docs-src"),
        is_git=True,
        repo_root=Path("/r"),
        scope_write=["/r/docs-src"],
        worktree_globs=WORKTREE_GLOBS,
    )
    registry = make_registry(source)

    def keep_source(item: ServedSource, _root: Path, *, exclusion_check: object) -> ServedSource:
        # 配信元はメモリ上の設定で作るため、ワークツリーの設定の再読み込みは受け取った配信元のまま返す
        return item

    monkeypatch.setattr(service_module, "load_source_at", keep_source)
    # 実行
    result = resolve_read_targets(registry=registry, cwd="/r/.claude/worktrees/x")
    # 検証
    assert result[0].base == Path("/r/.claude/worktrees/x/docs-src")
    assert result[0].worktree == Path("/r/.claude/worktrees/x")


def test_resolve_read_targets_when_reload_disabled(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """再読み込みしないときは配信中の配信元のまま（正常系）。"""
    # 準備
    source = make_served_source(
        id="sample",
        root=Path("/r/docs-src"),
        is_git=True,
        repo_root=Path("/r"),
        scope_write=["/r/docs-src"],
        worktree_globs=WORKTREE_GLOBS,
    )
    registry = make_registry(source)
    calls: list[Path] = []

    def record_load(item: ServedSource, root: Path, *, exclusion_check: object) -> ServedSource:
        calls.append(root)
        return item

    monkeypatch.setattr(service_module, "load_source_at", record_load)
    # 実行
    result = resolve_read_targets(
        registry=registry, cwd="/r/.claude/worktrees/x", reload_worktree=False
    )
    # 検証
    assert result[0].source is source
    assert result[0].worktree == Path("/r/.claude/worktrees/x")
    assert calls == []


def test_resolve_read_targets_when_worktree_reloads_config(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定で作り直した配信元を持たせる（正常系）。"""
    # 準備
    source = make_served_source(
        id="sample",
        root=Path("/r/docs-src"),
        is_git=True,
        repo_root=Path("/r"),
        scope_write=["/r/docs-src"],
        worktree_globs=WORKTREE_GLOBS,
    )
    registry = make_registry(source)
    notes = DocumentTable(
        id="notes", paths=["notes/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    reloaded = make_served_source(
        id="sample",
        root=Path("/r/.claude/worktrees/x/docs-src"),
        config=make_source_config(documents=[notes]),
        is_git=True,
        repo_root=Path("/r/.claude/worktrees/x"),
        worktree_globs=WORKTREE_GLOBS,
    )
    calls: list[Path] = []

    def fake_load_source_at(
        item: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        calls.append(root)
        return reloaded

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行
    by_worktree = resolve_read_targets(
        registry=registry, worktree="/r/.claude/worktrees/x", cwd="/r/.claude/worktrees/x"
    )
    by_cwd = resolve_read_targets(registry=registry, cwd="/r/.claude/worktrees/x")
    # 検証
    assert [row.id for row in by_worktree[0].source.config.documents] == ["notes"]
    assert [row.id for row in by_cwd[0].source.config.documents] == ["notes"]
    assert calls == [Path("/r/.claude/worktrees/x"), Path("/r/.claude/worktrees/x")]


def test_resolve_read_targets_when_worktree_config_invalid(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定が検証に通らない（異常系）。"""
    # 準備
    source = make_served_source(
        id="sample",
        root=Path("/r/docs-src"),
        is_git=True,
        repo_root=Path("/r"),
        scope_write=["/r/docs-src"],
        worktree_globs=WORKTREE_GLOBS,
    )
    registry = make_registry(source)

    def fake_load_source_at(
        item: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        raise ValidationFailedError(
            message="sample: documents[0].typo: 知らないキー",
            violations=[Violation(path="documents[0].typo", rule="知らないキー")],
        )

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行・検証
    with pytest.raises(ValidationFailedError, match="documents\\[0\\]\\.typo"):
        resolve_read_targets(
            registry=registry, worktree="/r/.claude/worktrees/x", cwd="/r/.claude/worktrees/x"
        )


def test_resolve_read_targets_when_all(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """`*` は参照できる配信元だけ（正常系）。"""
    # 準備
    notes = make_served_source(id="notes", root=Path("/n"), scope_read=["/r"], scope_write=[])
    other = make_served_source(id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[])
    registry = make_registry(sample, notes, other)
    # 実行
    result = resolve_read_targets(registry=registry, source="*", cwd="/r")
    # 検証
    assert [target.source.id for target in result] == ["sample", "notes"]


def test_resolve_read_targets_when_not_readable(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """権限が無い（異常系）。"""
    # 準備
    other = make_served_source(id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[])
    registry = make_registry(sample, other)
    # 実行・検証
    with pytest.raises(SourceNotReadableError) as exc_info:
        resolve_read_targets(registry=registry, source="other", cwd="/r")
    assert [item.source_id for item in exc_info.value.available] == ["sample"]


def test_resolve_read_targets_when_worktree_not_matched(
    sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """ワークツリーに当たらない（異常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError) as exc_info:
        resolve_read_targets(registry=registry, worktree="/tmp/x", cwd="/r")
    assert exc_info.value.patterns == sample.worktree_globs


def test_resolve_read_targets_when_ref_on_folder(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """Git の管理外に ref（異常系）。"""
    # 準備
    notes = make_served_source(
        id="notes", root=Path("/n"), is_git=False, scope_read=["/r"], scope_write=[]
    )
    registry = make_registry(notes)
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        resolve_read_targets(registry=registry, source="notes", ref="main", cwd="/r")
    assert [v.path for v in exc_info.value.violations] == ["ref"]


def test_resolve_write_target(
    sample: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーへ書く（正常系）。"""
    # 準備
    registry = make_registry(sample)

    def keep_source(source: ServedSource, _root: Path, *, exclusion_check: object) -> ServedSource:
        return source

    monkeypatch.setattr(service_module, "load_source_at", keep_source)
    # 実行
    result = resolve_write_target(registry=registry, cwd="/r/.claude/worktrees/x/docs")
    # 検証
    assert result.worktree == Path("/r/.claude/worktrees/x")
    assert result.access == "write"


def test_resolve_write_target_when_reload_disabled(
    sample: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """再読み込みしないときは配信中の配信元のまま（正常系）。"""
    # 準備
    registry = make_registry(sample)
    calls: list[Path] = []

    def record_load(source: ServedSource, root: Path, *, exclusion_check: object) -> ServedSource:
        calls.append(root)
        return source

    monkeypatch.setattr(service_module, "load_source_at", record_load)
    # 実行
    result = resolve_write_target(
        registry=registry,
        worktree="/r/.claude/worktrees/x",
        cwd="/r/.claude/worktrees/x/docs",
        reload_worktree=False,
    )
    # 検証
    assert result.source is sample
    assert result.worktree == Path("/r/.claude/worktrees/x")
    assert calls == []


def test_resolve_write_target_when_folder(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """Git の管理外はフォルダへ書く（正常系）。"""
    # 準備
    notes = make_served_source(id="notes", root=Path("/n"), is_git=False, scope_write=["/c"])
    registry = make_registry(notes)
    # 実行
    result = resolve_write_target(registry=registry, source="notes", cwd="/c")
    # 検証
    assert result.base == Path("/n")
    assert result.worktree is None


def test_resolve_write_target_when_read_only(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """読み取りだけ（異常系）。"""
    # 準備
    notes = make_served_source(id="notes", root=Path("/n"), scope_read=["/c"], scope_write=[])
    registry = make_registry(notes)
    # 実行・検証
    with pytest.raises(SourceNotWritableError) as exc_info:
        resolve_write_target(registry=registry, source="notes", cwd="/c")
    assert [(item.source_id, item.access) for item in exc_info.value.available] == [
        ("notes", "read")
    ]


def test_resolve_write_target_when_clone(
    sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """クローン本体へは書かない（異常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行・検証
    with pytest.raises(TargetIsCloneError) as exc_info:
        resolve_write_target(registry=registry, cwd="/r")
    assert exc_info.value.clone == "/r"


def test_resolve_write_target_when_clone_and_config_in_worktree(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """設定をワークツリーから読む配信元でも、クローン本体のパスを返す（異常系）。"""
    # 準備
    source = make_served_source(
        id="sample",
        root=Path("/r/.claude/worktrees/y"),
        config_files=[Path("/r/.claude/worktrees/y/project-index.yaml")],
        is_git=True,
        repo_root=Path("/r/.claude/worktrees/y"),
        main_root=Path("/r"),
        scope_write=["/r"],
        worktree_globs=WORKTREE_GLOBS,
    )
    registry = make_registry(source)
    # 実行・検証
    with pytest.raises(TargetIsCloneError, match="クローン本体です") as exc_info:
        resolve_write_target(registry=registry, source="sample", cwd="/r")
    assert exc_info.value.clone == "/r"


def test_resolve_read_targets_when_outside_scope(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """作業範囲の外を参考に読む（正常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    registry = make_registry(sample, other)
    # 実行
    with caplog.at_level(logging.INFO):
        result = resolve_read_targets(
            registry=registry, source="other", cwd="/r", outside_scope=True
        )
    # 検証
    messages = [record.getMessage() for record in caplog.records if record.levelno == logging.INFO]
    assert [(target.source.id, target.outside_scope, target.access) for target in result] == [
        ("other", True, "read")
    ]
    assert len([message for message in messages if "/r" in message and "other" in message]) == 1


def test_resolve_read_targets_when_outside_scope_in_scope(
    sample: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """scope に当たる配信元には付けない（正常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行
    with caplog.at_level(logging.INFO):
        result = resolve_read_targets(
            registry=registry, source="sample", cwd="/r", outside_scope=True
        )
    # 検証
    assert result[0].outside_scope is False
    assert [record for record in caplog.records if record.levelno == logging.INFO] == []


def test_resolve_read_targets_when_outside_scope_all(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """`*` には効かない（正常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    registry = make_registry(sample, other)
    # 実行
    result = resolve_read_targets(registry=registry, source="*", cwd="/r", outside_scope=True)
    # 検証
    assert [target.source.id for target in result] == ["sample"]


def test_resolve_read_targets_when_outside_read_disabled(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """外から読むのを断る配信元（異常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[], outside_read=False
    )
    registry = make_registry(sample, other)
    # 実行・検証
    with pytest.raises(SourceNotReadableError, match="other はこの作業場所") as exc_info:
        resolve_read_targets(registry=registry, source="other", cwd="/r", outside_scope=True)
    assert [step for step in exc_info.value.next_steps if "outside_scope" in step] == []


def test_resolve_read_targets_when_not_readable_guides_outside(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """外から参照できることを案内する（異常系）。"""
    # 準備
    other = make_served_source(
        id="other", root=Path("/o"), scope_read=["/zzz"], scope_write=[], outside_read=True
    )
    registry = make_registry(sample, other)
    # 実行・検証
    with pytest.raises(SourceNotReadableError, match="other はこの作業場所") as exc_info:
        resolve_read_targets(registry=registry, source="other", cwd="/r")
    assert len([step for step in exc_info.value.next_steps if "outside_scope: true" in step]) == 1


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


def test_resolve_write_target_when_worktree_config(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定で再読み込みした配信元を使う（正常系）。"""
    # 準備
    registry = make_registry(sample)
    reloaded = make_served_source(id="sample", root=Path("/r/.claude/worktrees/x"))
    calls: list[tuple[ServedSource, Path]] = []

    def fake_load_source_at(
        source: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        calls.append((source, root))
        return reloaded

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行
    result = resolve_write_target(
        registry=registry, worktree="/r/.claude/worktrees/x", cwd="/r/.claude/worktrees/x"
    )
    # 検証
    assert result.source is reloaded
    assert calls == [(sample, Path("/r/.claude/worktrees/x"))]


def test_resolve_write_target_when_folder_not_reloaded(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git の管理外は再読み込みしない（正常系）。"""
    # 準備
    notes = make_served_source(id="notes", root=Path("/n"), is_git=False, scope_write=["/c"])
    registry = make_registry(notes)

    def fail_load_source_at(
        source: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        pytest.fail(f"load_source_at が呼ばれた: {source.id} {root}")

    monkeypatch.setattr(service_module, "load_source_at", fail_load_source_at)
    # 実行
    result = resolve_write_target(registry=registry, source="notes", cwd="/c")
    # 検証
    assert result.source is notes


def test_resolve_write_target_when_worktree_config_invalid(
    sample: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定が検証に通らない（異常系）。"""
    # 準備
    registry = make_registry(sample)
    error = ValidationFailedError(message="sample: project-index.yaml: required")

    def fake_load_source_at(
        source: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        raise error

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        resolve_write_target(
            registry=registry, worktree="/r/.claude/worktrees/x", cwd="/r/.claude/worktrees/x"
        )
    assert exc_info.value is error


def test_resolve_read_targets_when_disk_storage_worktree_cwd(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """disk の配信元はワークツリーに読み替えない（正常系）。"""
    # 準備
    source = make_served_source(
        id="company",
        root=Path("/r"),
        is_git=False,
        repo_root=None,
        scope_read=["/r/**"],
        scope_write=["/r"],
        worktree_globs=[],
        storage="disk",
    )
    registry = make_registry(source)
    # 実行
    result = resolve_read_targets(registry=registry, source="company", cwd="/r/.claude/worktrees/x")
    # 検証
    assert result[0].base == Path("/r")
    assert result[0].worktree is None
    assert result[0].commit is None


@pytest.mark.parametrize(
    ("ref", "worktree"),
    [
        pytest.param("develop", None, id="ref"),
        pytest.param(None, "/r/.claude/worktrees/x", id="worktree"),
    ],
)
def test_resolve_read_targets_when_disk_storage_ref(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    ref: str | None,
    worktree: str | None,
) -> None:
    """disk の配信元に ref・worktree を渡す（異常系）。"""
    # 準備
    source = make_served_source(
        id="company", root=Path("/r"), scope_write=["/r"], worktree_globs=[], storage="disk"
    )
    registry = make_registry(source)
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="disk"):
        resolve_read_targets(
            registry=registry, source="company", ref=ref, worktree=worktree, cwd="/r"
        )


def test_resolve_write_target_when_disk_storage(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """disk の配信元はクローン本体へ書く（正常系）。"""
    # 準備
    source = make_served_source(
        id="company",
        root=Path("/r"),
        is_git=False,
        repo_root=None,
        scope_write=["/r"],
        worktree_globs=[],
        storage="disk",
    )
    registry = make_registry(source)
    # 実行
    result = resolve_write_target(registry=registry, source="company", cwd="/r")
    # 検証
    assert result.base == Path("/r")
    assert result.worktree is None


def test_resolve_write_target_when_disk_storage_worktree(
    make_served_source: Callable[..., ServedSource], make_registry: Callable[..., FakeRegistry]
) -> None:
    """disk の配信元に worktree を渡す（異常系）。"""
    # 準備
    source = make_served_source(
        id="company", root=Path("/r"), scope_write=["/r"], worktree_globs=[], storage="disk"
    )
    registry = make_registry(source)
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="disk"):
        resolve_write_target(
            registry=registry, source="company", worktree="/r/.claude/worktrees/x", cwd="/r"
        )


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


def test_resolve_read_targets_when_builtin_outside(
    sample: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """組み込みの配信元を作業範囲の外として参照する（正常系）。"""
    # 準備
    builtin = make_served_source(
        id="project-index",
        root=Path("/clone"),
        scope_read=[],
        scope_write=[],
        outside_read=True,
        builtin=True,
    )
    registry = make_registry(sample)
    registry._builtin = builtin
    # 実行
    result = resolve_read_targets(
        registry=registry, source="project-index", cwd="/r", outside_scope=True
    )
    every = resolve_read_targets(registry=registry, source="*", cwd="/r", outside_scope=True)
    # 検証
    assert [(target.source.id, target.outside_scope, target.access) for target in result] == [
        ("project-index", True, "read")
    ]
    assert [target.source.id for target in every] == ["sample"]


def test_resolve_write_target_when_builtin(
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """組み込みの配信元には書き込めない（異常系）。"""
    # 準備
    builtin = make_served_source(
        id="project-index",
        root=Path("/clone"),
        scope_read=[],
        scope_write=[],
        outside_read=True,
        builtin=True,
    )
    registry = make_registry()
    registry._builtin = builtin
    # 実行・検証
    with pytest.raises(SourceNotWritableError, match="project-index"):
        resolve_write_target(registry=registry, source="project-index", cwd="/clone")
