from __future__ import annotations

import sys
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.sources.types import DocumentTable, ServedSource, SourceConfig

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.document_caches import DocumentCaches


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
