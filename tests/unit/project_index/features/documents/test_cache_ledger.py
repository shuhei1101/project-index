from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import (
    CacheLedger,
    CacheUnit,
    document_weight,
)
from project_index.features.documents.types import Document

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject

A = CacheUnit(kind="worktree", source="sample", root=Path("/a"))
B = CacheUnit(kind="revision", source="sample", root=Path("/b"))
# 本文 1,000 文字で本文のファイルを持つ文書の大きさ
WEIGHT = 5513


def _document(
    document_id: str = "a",
    *,
    body_path: str | None = "a.md",
    metadata: YamlObject | None = None,
) -> Document:
    """本文が ASCII 1,000 文字の文書を作る（呼ぶたびに別のオブジェクト）。"""
    return Document(
        id=document_id,
        kind="rules",
        source_id="sample",
        path=f"rules/{document_id}.yaml",
        record_index=None,
        data={},
        body="x" * 1000,
        body_path=body_path,
        metadata=metadata or {},
        version="v1",
        created=None,
        updated=None,
    )


def test_document_weight() -> None:
    """本文のファイルを持つ文書は本文と固定の大きさのみ（正常系）。"""
    # 準備
    document = _document()
    # 実行
    result = document_weight(document)
    # 検証
    assert result == 5513


def test_document_weight_when_no_body_file() -> None:
    """本文のファイルを持たない文書は値の辞書の分を加える（正常系）。"""
    # 準備
    document = _document(body_path=None)
    # 実行
    result = document_weight(document)
    # 検証
    assert result == 7137


def test_cache_ledger_hold() -> None:
    """内容が同じ文書を 2 つの単位で共有する（正常系）。"""
    # 準備
    ledger = CacheLedger()
    first = _document()
    second = _document()
    # 実行
    held_first = ledger.hold(A, [first])
    held_second = ledger.hold(B, [second])
    # 検証
    assert held_first[0] is first
    assert held_second[0] is first
    assert ledger.total == WEIGHT
    assert [(row.kind, row.entries, row.mb) for row in ledger.rows()] == [
        ("revision", 1, WEIGHT / 1024**2),
        ("worktree", 1, WEIGHT / 1024**2),
    ]


def test_cache_ledger_hold_when_metadata_differs() -> None:
    """本文が同じでもメタデータが違う文書は共有しない（正常系）。"""
    # 準備
    ledger = CacheLedger()
    first = _document(metadata={"name": "A"})
    second = _document(metadata={"name": "B"})
    # 実行
    held_first = ledger.hold(A, [first])
    held_second = ledger.hold(B, [second])
    # 検証
    assert held_first[0] is first
    assert held_second[0] is second
    assert ledger.total == 11026


def test_cache_ledger_release() -> None:
    """保持する単位が残っている間は合計に数える（正常系）。"""
    # 準備
    ledger = CacheLedger()
    held = ledger.hold(A, [_document()])
    ledger.hold(B, [_document()])
    # 実行
    freed_first = ledger.release(A, held)
    total_first = ledger.total
    freed_second = ledger.release(B, held)
    # 検証
    assert freed_first == 0
    assert total_first == WEIGHT
    assert freed_second == WEIGHT
    assert ledger.total == 0


def test_cache_ledger_release_when_held_twice() -> None:
    """同じ単位で 2 回保持した文書は、2 回解放するまで残る（正常系）。"""
    # 準備
    ledger = CacheLedger()
    held = ledger.hold(A, [_document()])
    ledger.hold(A, held)
    # 実行
    ledger.release(A, held)
    total_first = ledger.total
    ledger.release(A, held)
    # 検証
    assert total_first == WEIGHT
    assert ledger.total == 0


def test_cache_ledger_set_extra() -> None:
    """文書以外の大きさを置き換える（正常系）。"""
    # 準備
    ledger = CacheLedger()
    unit = CacheUnit(kind="dates", source="sample", root=Path("/a"), key="c1:.")
    # 実行
    first = (ledger.set_extra(unit, entries=1, size=100), ledger.total)
    second = (ledger.set_extra(unit, entries=2, size=200), ledger.total)
    third = (ledger.set_extra(unit, entries=0, size=0), ledger.total)
    # 検証
    assert first == (0, 100)
    assert second == (0, 200)
    assert third == (200, 0)
    assert ledger.rows() == []


def test_cache_ledger_set_extra_when_order_kept() -> None:
    """大きさの記録では使用した順を変えない（正常系）。"""
    # 準備
    ledger = CacheLedger()
    ledger.hold(A, [_document("a")])
    ledger.hold(B, [_document("b")])
    # 実行
    ledger.set_extra(A, entries=0, size=100)
    oldest_first = ledger.oldest()
    ledger.set_extra(A, entries=0, size=0)
    oldest_second = ledger.oldest()
    # 検証
    assert oldest_first == A
    assert oldest_second == A


def test_cache_ledger_oldest() -> None:
    """使用した単位を最後にする（正常系）。"""
    # 準備
    ledger = CacheLedger()
    ledger.hold(A, [_document("a")])
    ledger.hold(B, [_document("b")])
    ledger.use(A)
    # 実行
    result = ledger.oldest()
    # 検証
    assert result == B


def test_cache_ledger_oldest_when_single() -> None:
    """残りが 1 単位なら `None`（正常系）。"""
    # 準備
    ledger = CacheLedger()
    ledger.hold(A, [_document()])
    # 実行
    result = ledger.oldest()
    # 検証
    assert result is None


def test_cache_ledger_rows() -> None:
    """種類と配信元ごとに合計する（正常系）。"""
    # 準備
    ledger = CacheLedger()
    ledger.hold(A, [_document("a")])
    ledger.hold(CacheUnit(kind="worktree", source="sample", root=Path("/c")), [_document("b")])
    ledger.hold(CacheUnit(kind="revision", source="other", root=Path("/d")), [_document("c")])
    # 実行
    result = ledger.rows()
    # 検証
    assert [(row.kind, row.source, row.entries) for row in result] == [
        ("revision", "other", 1),
        ("worktree", "sample", 2),
    ]
