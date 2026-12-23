"""書き換えた文書のまとめての検査と、改名前の ID の決定の単体テスト。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from project_index.features.write.batch_check import batch_failures, renamed_ids

from project_index.features.write.types import WriteResultItem
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession


def test_renamed_ids() -> None:
    """文書が無くなった改名前の ID のみを返却する（正常系）。"""
    # 準備
    results = [
        WriteResultItem(index=0, id="b", status="renamed", renamed_from="a"),
        WriteResultItem(index=1, id="c", status="renamed", renamed_from="b"),
        WriteResultItem(index=2, id="d", status="renamed", renamed_from="d"),
        WriteResultItem(index=3, id="f", status="renamed", renamed_from="e"),
        WriteResultItem(index=4, id="e", status="created"),
        WriteResultItem(index=5, id="g", status="failed"),
    ]
    # 実行
    result = renamed_ids(results, {"a", "d", "e", "g"}, {"c", "d", "e", "f", "g"})
    # 検証
    assert result == ["a"]


def test_renamed_ids_when_no_rename() -> None:
    """改名が無い（正常系）。"""
    # 準備
    results = [
        WriteResultItem(index=0, id="a", status="updated"),
        WriteResultItem(index=1, id="b", status="created"),
    ]
    # 実行・検証
    assert renamed_ids(results, {"a"}, {"a", "b"}) == []


def _checker(violating: set[str]) -> tuple[DocumentChecker, list[tuple[list[str], object]]]:
    """受け取った文書の ID と `renamed_ids` を記録し、`violating` の文書に違反を返却する偽物の検査を作る。"""
    calls: list[tuple[list[str], object]] = []

    def check_batch(
        _target: object, documents: Sequence[Document], **kwargs: object
    ) -> list[list[Violation]]:
        calls.append(([document.id for document in documents], kwargs["renamed_ids"]))
        return [
            [Violation(path="name", rule="batch: NG")] if document.id in violating else []
            for document in documents
        ]

    return cast("DocumentChecker", SimpleNamespace(check_batch=check_batch)), calls


def _session(*documents: Document) -> WriteSession:
    """文書を持つ作業状態の偽物を作る。"""
    docs = {document.id: document for document in documents}
    return cast("WriteSession", SimpleNamespace(target=None, docs=docs, deadline=None))


def test_batch_failures(make_document: Callable[..., Document]) -> None:
    """改名前の要素を除外し、改名前の ID を指定する（正常系）。"""
    # 準備
    old = make_document(id="a")
    new = make_document(id="b")
    checker, calls = _checker(set())
    # 実行
    result = batch_failures(_session(new), checker, {"a": (0, old), "b": (1, new)}, ["a"])
    # 検証
    assert calls == [(["b"], ["a"])]
    assert result == {}


def test_batch_failures_when_violation(make_document: Callable[..., Document]) -> None:
    """違反を操作の添字ごとにまとめる（異常系）。"""
    # 準備
    first = make_document(id="a")
    second = make_document(id="b")
    third = make_document(id="c")
    checker, _ = _checker({"a", "b"})
    # 実行
    result = batch_failures(
        _session(first, second, third),
        checker,
        {"a": (0, first), "b": (0, second), "c": (1, third)},
        [],
    )
    # 検証
    assert list(result) == [0]
    assert len(result[0].violations) == 2
