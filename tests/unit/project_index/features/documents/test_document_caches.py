from __future__ import annotations

import logging
import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import schema_cache as schema_cache_module
from project_index.features.documents.store import DocumentStore
from project_index.features.documents.types import LoadResult
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.sources.types import DocumentTable, ServedSource, SourceConfig

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.document_caches import DocumentCaches
    from project_index.shared.json_types import YamlObject


@pytest.fixture
def document_store(tmp_path: Path) -> DocumentStore:
    """リビジョンの書き出しを `tmp_path` に置く文書のストアを返す。"""
    return DocumentStore(SnapshotStore(tmp_path / "snapshots"))


@pytest.fixture
def revision_target(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Target:
    """文書 1 件とスキーマを持つ git の配信元の、`develop` の読む場所を返す。"""
    root = git_repo({"rules/a.yaml": "id: a\n", "schemas/rule.schema.yaml": "type: object\n"})
    table = DocumentTable(
        id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    source = make_served_source(
        id="sample",
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[table], default_ref="develop"),
    )
    return make_target(source, ref="develop", commit=run_git(root, "rev-parse", "HEAD").strip())


def _schema_entries(caches: DocumentCaches) -> list[int]:
    """内訳の種類のスキーマの行の件数を返す。"""
    return [row.entries for row in caches.usage().rows if row.kind == "schema"]


def test_document_caches_usage(
    document_store: DocumentStore, revision_target: Target, make_target: Callable[..., Target]
) -> None:
    """種類と配信元ごとの行と、大きさを見積もらない種類の行（正常系）。"""
    # 準備
    root = revision_target.source.root
    document_store.load(make_target(revision_target.source, base=root, worktree=root))
    document_store.schema(revision_target, "rules")
    # 実行
    result = document_store.caches.usage()
    # 検証
    rows = {row.kind: row for row in result.rows}
    assert rows["worktree"].source == "sample"
    assert rows["worktree"].entries == 1
    assert rows["worktree"].mb is not None
    assert rows["dates"].entries == 2
    assert rows["dates"].mb is not None
    assert rows["schema"].source is None
    assert rows["schema"].entries == 1
    assert rows["schema"].mb is None
    assert result.limit_mb == sys.maxsize / 1024**2


def test_document_caches_prune(document_store: DocumentStore, revision_target: Target) -> None:
    """文書を保持していない commit のスキーマを削除する（正常系）。"""
    # 準備
    caches = document_store.caches
    document_store.load(revision_target)
    document_store.schema(revision_target, "rules")
    # 実行
    caches.prune()
    held = _schema_entries(caches)
    last = caches.ledger.last()
    assert last is not None
    caches.drop_unit(last[0])
    caches.prune()
    # 検証
    assert held == [1]
    assert _schema_entries(caches) == []


def test_document_caches_drop_unit_when_root_shared(
    document_store: DocumentStore,
    revision_target: Target,
    make_target: Callable[..., Target],
) -> None:
    """読むフォルダが同じ 2 つの配信元の単位を全て破棄すると、台帳に大きさが残らない（正常系）。"""
    # 準備
    first = replace(revision_target.source, id="first")
    second = replace(revision_target.source, id="second")
    root = first.root
    caches = document_store.caches
    document_store.load(make_target(first, base=root, worktree=root))
    (root / "rules" / "b.yaml").write_text("id: b\n", encoding="utf-8")
    document_store.load(make_target(second, base=root, worktree=root))
    # 実行
    for _ in range(caches.ledger.count()):
        last = caches.ledger.last()
        assert last is not None
        caches.drop_unit(last[0])
    # 検証
    assert caches.ledger.count() == 0
    assert caches.ledger.total == 0


RULES_TABLE = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
)


@pytest.fixture
def make_worktree_target(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[[str], Target]:
    """文書 1 件を持つ git の配信元を ID ごとに作り、そのワークツリーの読む場所を返す関数を返す。"""

    def _make(source_id: str) -> Target:
        root = git_repo({"rules/a.yaml": "id: a\n"}, name=source_id)
        worktree = root / ".claude" / "worktrees" / "x"
        run_git(root, "worktree", "add", "-b", "feat/x", str(worktree))
        source = make_served_source(
            id=source_id,
            root=root,
            is_git=True,
            repo_root=root,
            config=make_source_config(documents=[RULES_TABLE], default_ref="develop"),
        )
        return make_target(source, base=worktree, worktree=worktree)

    return _make


def _worktree_sources(caches: DocumentCaches) -> list[str | None]:
    """内訳の種類のワークツリーの行の配信元を返す。"""
    return [row.source for row in caches.usage().rows if row.kind == "worktree"]


def _loaded_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """文書を読み込んだログの本文を返す。"""
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("文書を読み込んだ")
    ]


def test_document_caches_retain_sources(
    document_store: DocumentStore,
    make_worktree_target: Callable[[str], Target],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """残す配信元のワークツリーを残し、ほかの配信元の分を捨てる（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    a = make_worktree_target("a")
    b = make_worktree_target("b")
    first = document_store.load(a)
    document_store.load(b)
    # 実行
    document_store.caches.retain_sources({"a"})
    kept = (document_store.has_worktree(a), document_store.has_worktree(b))
    sources = _worktree_sources(document_store.caches)
    second = document_store.load(a)
    # 検証
    assert kept == (True, False)
    assert sources == ["a"]
    assert second.documents[0] is first.documents[0]
    assert len([message for message in _loaded_logs(caplog) if str(a.base) in message]) == 1


def test_document_caches_retain_sources_when_root_shared(
    document_store: DocumentStore,
    make_worktree_target: Callable[[str], Target],
    make_source_config: Callable[..., SourceConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """同じフォルダを使用する一方の配信元を捨てても、もう一方の読み込みを残す（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    first = make_worktree_target("first")
    config = make_source_config(documents=[RULES_TABLE.model_copy(update={"id": "others"})])
    second = replace(first, source=replace(first.source, id="second", config=config))
    caches = document_store.caches
    document_store.load(first)
    document_store.load(second)
    # 実行
    caches.retain_sources({"second"})
    kept = (document_store.has_worktree(second), _worktree_sources(caches))
    document_store.load(second)
    logs = _loaded_logs(caplog)
    caches.retain_sources(set())
    dropped = (document_store.has_worktree(second), _worktree_sources(caches))
    # 検証
    assert kept == (True, ["second"])
    assert len([message for message in logs if "source=second" in message]) == 1
    assert dropped == (False, [])


def test_document_caches_retain_sources_when_rewalking(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """たどり直しの途中で破棄しても、台帳に大きさを残さない（正常系）。"""
    # 準備
    caches = document_store.caches
    root = tmp_path / "ws"
    write_files(root, {"rules/a.yaml": "id: a\n"})

    def load(files: Sequence[str], collected: dict[str, list[str]]) -> LoadResult:
        return LoadResult()

    def discard_and_load(files: Sequence[str], collected: dict[str, list[str]]) -> LoadResult:
        caches.retain_sources({"b"})
        return LoadResult()

    caches.worktree_walks.load("a", root, [RULES_TABLE], load)
    caches.worktree_walks.load("b", root, [RULES_TABLE], load)
    write_files(root, {"rules/b.yaml": "id: b\n"})
    stat = (root / "rules").stat()
    os.utime(root / "rules", ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    # 実行
    caches.worktree_walks.load("a", root, [RULES_TABLE], discard_and_load)
    sources = _worktree_sources(caches)
    caches.retain_sources(set())
    # 検証
    assert sources == ["a"]
    assert caches.ledger.count() == 0
    assert caches.ledger.total == 0


def test_document_caches_retain_sources_when_id_changed(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """捨てた配信元のフォルダを別の ID で読み込む（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n"})
    config = make_source_config(documents=[RULES_TABLE])
    document_store.load(make_target(make_served_source(id="a", root=root, config=config)))
    # 実行
    document_store.caches.retain_sources(set())
    result = document_store.load(make_target(make_served_source(id="b", root=root, config=config)))
    # 検証
    assert [document.source_id for document in result.documents] == ["b", "b"]


def test_document_caches_retain_sources_when_startup_schema_changed(
    document_store: DocumentStore,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """残す配信元以外の起動時のスキーマのみを解き直す（正常系）。"""
    # 準備
    calls: list[str] = []
    original = schema_cache_module.startup_schema

    def recording(source: ServedSource, table: DocumentTable) -> YamlObject:
        calls.append(source.id)
        return original(source, table)

    monkeypatch.setattr(schema_cache_module, "startup_schema", recording)
    config = make_source_config(documents=[RULES_TABLE])
    a = make_served_source(id="a", config=config, schemas={"rules": {"title": "更新前"}})
    b = make_served_source(id="b", config=config, schemas={"rules": {"title": "b"}})
    changed = replace(a, schemas={"rules": {"title": "更新後"}})
    document_store.schema(make_target(a), "rules")
    document_store.schema(make_target(b), "rules")
    # 実行
    document_store.caches.retain_sources({"b"})
    result = document_store.schema(make_target(changed), "rules")
    document_store.schema(make_target(b), "rules")
    # 検証
    assert result == {"title": "更新後"}
    assert sorted(calls) == ["a", "a", "b"]
