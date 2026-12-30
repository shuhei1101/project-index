import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.access import service as service_module
from project_index.features.access.service import (
    resolve_read_targets,
    resolve_write_target,
)
from project_index.features.history.types import ResolvedRef
from project_index.features.sources.types import DocumentTable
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


@pytest.fixture
def cloned(tmp_path: Path, make_served_source: Callable[..., ServedSource]) -> ServedSource:
    """実在するワークツリー x（中に `docs`）を持つ Git の配信元 sample を返す。"""
    (tmp_path / ".claude" / "worktrees" / "x" / "docs").mkdir(parents=True)
    return make_served_source(
        id="sample",
        root=tmp_path,
        config_files=[tmp_path / "project-index.yaml"],
        is_git=True,
        repo_root=tmp_path,
        scope_write=[str(tmp_path)],
        worktree_globs=[str(tmp_path / ".claude" / "worktrees" / "*")],
    )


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
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定で作り直した配信元を持たせる（正常系）。"""
    # 準備
    worktree = tmp_path / ".claude" / "worktrees" / "x"
    worktree.mkdir(parents=True)
    source = make_served_source(
        id="sample",
        root=tmp_path / "docs-src",
        is_git=True,
        repo_root=tmp_path,
        scope_write=[str(tmp_path / "docs-src")],
        worktree_globs=[str(tmp_path / ".claude" / "worktrees" / "*")],
    )
    registry = make_registry(source)
    notes = DocumentTable(
        id="notes", paths=["notes/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    reloaded = make_served_source(
        id="sample",
        root=worktree / "docs-src",
        config=make_source_config(documents=[notes]),
        is_git=True,
        repo_root=worktree,
        worktree_globs=[str(tmp_path / ".claude" / "worktrees" / "*")],
    )
    calls: list[Path] = []

    def fake_load_source_at(
        item: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        calls.append(root)
        return reloaded

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行
    by_worktree = resolve_read_targets(registry=registry, worktree=str(worktree), cwd=str(worktree))
    by_cwd = resolve_read_targets(registry=registry, cwd=str(worktree))
    # 検証
    assert [row.id for row in by_worktree[0].source.config.documents] == ["notes"]
    assert [row.id for row in by_cwd[0].source.config.documents] == ["notes"]
    assert calls == [worktree, worktree]


def test_resolve_read_targets_when_worktree_config_invalid(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定が検証に通らない（異常系）。"""
    # 準備
    worktree = tmp_path / ".claude" / "worktrees" / "x"
    worktree.mkdir(parents=True)
    source = make_served_source(
        id="sample",
        root=tmp_path / "docs-src",
        is_git=True,
        repo_root=tmp_path,
        scope_write=[str(tmp_path / "docs-src")],
        worktree_globs=[str(tmp_path / ".claude" / "worktrees" / "*")],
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
        resolve_read_targets(registry=registry, worktree=str(worktree), cwd=str(worktree))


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
    tmp_path: Path, sample: ServedSource, make_registry: Callable[..., FakeRegistry]
) -> None:
    """ワークツリーに当たらない（異常系）。"""
    # 準備
    registry = make_registry(sample)
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError) as exc_info:
        resolve_read_targets(registry=registry, worktree=str(tmp_path), cwd="/r")
    assert exc_info.value.patterns == sample.worktree_globs


@pytest.mark.parametrize(
    "worktree",
    [
        pytest.param("bug/foo", id="relative"),
        pytest.param("{root}/.claude/worktrees/x/nope", id="missing-in-worktree"),
        pytest.param("{root}/.claude/worktrees/none", id="missing-worktree"),
    ],
)
def test_resolve_read_targets_when_worktree_invalid(
    worktree: str,
    cloned: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """絶対パスでない・存在しない worktree は、サーバーの作業場所のワークツリーに読み替えない（異常系）。"""
    # 準備
    registry = make_registry(cloned)
    monkeypatch.chdir(cloned.root / ".claude" / "worktrees" / "x")
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError, match="worktree"):
        resolve_read_targets(
            registry=registry,
            worktree=worktree.format(root=cloned.root),
            cwd=str(cloned.root),
            reload_worktree=False,
        )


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
    cloned: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """再読み込みしないときは配信中の配信元のまま（正常系）。"""
    # 準備
    worktree = cloned.root / ".claude" / "worktrees" / "x"
    registry = make_registry(cloned)
    calls: list[Path] = []

    def record_load(source: ServedSource, root: Path, *, exclusion_check: object) -> ServedSource:
        calls.append(root)
        return source

    monkeypatch.setattr(service_module, "load_source_at", record_load)
    # 実行
    result = resolve_write_target(
        registry=registry,
        worktree=str(worktree),
        cwd=str(worktree / "docs"),
        reload_worktree=False,
    )
    # 検証
    assert result.source is cloned
    assert result.worktree == worktree
    assert calls == []


@pytest.mark.parametrize(
    "worktree",
    [
        pytest.param("bug/foo", id="relative"),
        pytest.param("{root}/.claude/worktrees/x/nope", id="missing-in-worktree"),
        pytest.param("{root}/.claude/worktrees/none", id="missing-worktree"),
    ],
)
def test_resolve_write_target_when_worktree_invalid(
    worktree: str,
    cloned: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """絶対パスでない・存在しない worktree は、サーバーの作業場所のワークツリーに読み替えない（異常系）。"""
    # 準備
    registry = make_registry(cloned)
    monkeypatch.chdir(cloned.root / ".claude" / "worktrees" / "x")
    # 実行・検証
    with pytest.raises(WorktreeNotMatchedError, match="worktree"):
        resolve_write_target(
            registry=registry,
            worktree=worktree.format(root=cloned.root),
            cwd=str(cloned.root),
            reload_worktree=False,
        )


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


def test_resolve_write_target_when_worktree_config(
    cloned: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定で再読み込みした配信元を使う（正常系）。"""
    # 準備
    worktree = cloned.root / ".claude" / "worktrees" / "x"
    registry = make_registry(cloned)
    reloaded = make_served_source(id="sample", root=worktree)
    calls: list[tuple[ServedSource, Path]] = []

    def fake_load_source_at(
        source: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        calls.append((source, root))
        return reloaded

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行
    result = resolve_write_target(registry=registry, worktree=str(worktree), cwd=str(worktree))
    # 検証
    assert result.source is reloaded
    assert calls == [(cloned, worktree)]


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
    cloned: ServedSource,
    make_registry: Callable[..., FakeRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定が検証に通らない（異常系）。"""
    # 準備
    worktree = cloned.root / ".claude" / "worktrees" / "x"
    registry = make_registry(cloned)
    error = ValidationFailedError(message="sample: project-index.yaml: required")

    def fake_load_source_at(
        source: ServedSource, root: Path, *, exclusion_check: object
    ) -> ServedSource:
        raise error

    monkeypatch.setattr(service_module, "load_source_at", fake_load_source_at)
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        resolve_write_target(registry=registry, worktree=str(worktree), cwd=str(worktree))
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
