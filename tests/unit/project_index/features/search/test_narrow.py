from __future__ import annotations

import dataclasses
import sqlite3
from datetime import date
from typing import TYPE_CHECKING

import pytest
from project_index.features.documents.parse_build import build_documents, parse_text
from project_index.features.documents.parse_database import ParseDatabase, WaitBudget
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.parsed import ParsedBody, ParsedFileKey
from project_index.features.search.narrow import narrow_documents

from project_index.features.search.filters import match_filter
from project_index.features.search.types import Condition, Group
from project_index.features.sources.types import DocumentTable

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from project_index.features.documents.parsed import RowRef

    from project_index.features.documents.types import Document

TODAY = date(2026, 12, 23)
ITEMS = DocumentTable(
    id="items", paths=["items.yaml"], schema_path="schemas/rule.schema.yaml", records="items"
)

# NFKC・casefold で変わる文字、NUL 文字、空の本文に近い値、入れ子の値を含む 20 件
VALUES = [
    "{name: ABC}",
    "{name: ＡＢＣ}",
    "{name: abc def}",
    "{name: straße}",
    "{name: STRASSE}",
    "{name: ｶﾞ}",
    "{name: ガ}",
    '{name: "a\\0b"}',
    '{name: ""}',
    "{}",
    "{nest: {deep: [ABC, x]}}",
    "{nest: [a, bc]}",
    '{name: "ab\\ncd"}',
    '{name: "100%_ok"}',
    "{name: a}",
    "{name: ab}",
    "{name: 1}",
    "{flag: true}",
    "{name: 日本語の文書}",
    "{name: 文書, kind: note}",
]


def _match(condition: Condition, document: Document) -> bool:
    """条件 1 つを文書に照合する。"""
    return match_filter(condition, document, fields={}, today=TODAY)


@pytest.fixture
def store(tmp_path: Path) -> ParseStore:
    """`tmp_path` の解析結果の保存先を返す。"""
    database = ParseDatabase(tmp_path / "parse-store.sqlite3")
    database.open()
    return ParseStore(database)


def _build(values: Sequence[str]) -> tuple[list[Document], Callable[[ParseStore], None]]:
    """要素ごとの文書と、それを保存する関数を返す。"""
    text = "items:\n" + "".join(f"- {value}\n" for value in values)
    key = ParsedFileKey(source_id="s", path="items.yaml", content_sha=text, table_hash="items")
    file = parse_text(text, key, ITEMS)
    no_body: Callable[[str], ParsedBody | None] = {}.get
    documents, _ = build_documents(file, ITEMS, no_body)

    def save(store: ParseStore) -> None:
        assert store.save([file], [], WaitBudget(1)) == "done"

    return documents, save


def _condition(field: str, op: str, *values: str, **options: object) -> Condition:
    """条件を作る。"""
    return Condition.model_validate({"field": field, "op": op, "values": list(values), **options})


CONTAINS = _condition("body", "contains", "abc")


@pytest.mark.parametrize(
    "node",
    [
        pytest.param(CONTAINS, id="body_contains"),
        pytest.param(_condition("*", "contains", "ABC"), id="any_contains"),
        pytest.param(_condition("*", "contains", "a"), id="one_char"),
        pytest.param(_condition("*", "contains", "bc", "ガ"), id="match_any"),
        pytest.param(_condition("*", "contains", "a", "b", match="all"), id="match_all"),
        pytest.param(_condition("*", "eq", "strasse"), id="any_eq"),
        pytest.param(_condition("*", "prefix", "ab"), id="any_prefix"),
        pytest.param(_condition("*", "suffix", "bc"), id="any_suffix"),
        pytest.param(_condition("body", "contains", "%_"), id="like_chars"),
        pytest.param(_condition("*", "contains", "a\0b"), id="nul"),
        pytest.param(_condition("*", "contains", ""), id="empty_word"),
        pytest.param(_condition("body", "regex", "a.c"), id="regex"),
        pytest.param(_condition("*", "ne", "abc"), id="ne"),
        pytest.param(_condition("body", "not_contains", "abc"), id="not_contains"),
        pytest.param(_condition("*", "glob", "a*"), id="glob"),
        pytest.param(_condition("body", "exists"), id="exists"),
        pytest.param(_condition("*", "contains", "ABC", case_sensitive=True), id="case_sensitive"),
        pytest.param(
            Group.model_validate({"and": [CONTAINS, _condition("name", "eq", "abc")]}), id="and"
        ),
        pytest.param(
            Group.model_validate({"or": [CONTAINS, _condition("*", "contains", "文書")]}), id="or"
        ),
        pytest.param(
            Group.model_validate({"or": [CONTAINS, _condition("body", "regex", "^nest")]}),
            id="or_regex",
        ),
        pytest.param(Group.model_validate({"not": CONTAINS}), id="not"),
        pytest.param(
            Group.model_validate(
                {"and": [{"not": CONTAINS}, {"or": [_condition("*", "contains", "a"), CONTAINS]}]}
            ),
            id="nested",
        ),
    ],
)
def test_narrow_documents_when_result_same(store: ParseStore, node: Condition | Group) -> None:
    """絞り込みの有無で結果が変わらない（正常系）。"""
    # 準備
    documents, save = _build(VALUES)
    save(store)
    # 実行
    narrowed = narrow_documents(node, documents, store, _match)
    # 検証
    expected = [d for d in documents if match_filter(node, d, fields={}, today=TODAY)]
    result = [d for d in narrowed if match_filter(node, d, fields={}, today=TODAY)]
    assert len(documents) == 20
    assert [d.id for d in result] == [d.id for d in expected]


def test_narrow_documents_when_row_missing(store: ParseStore) -> None:
    """保存した行が無い文書を残す（正常系）。"""
    # 準備
    old, save_old = _build(["{name: old}"])
    save_old(store)

    def corrupt(_connection: sqlite3.Connection, _generation: int) -> None:
        error = sqlite3.DatabaseError("injected")
        error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise error

    store.database.read(corrupt, None)
    unsaved, _ = _build(["{name: unsaved}"])
    deleted, save_deleted = _build(["{name: deleted}"])
    save_deleted(store)

    def delete(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute("DELETE FROM parsed_documents")
        connection.execute("DELETE FROM parsed_bodies")

    store.database.write(delete, WaitBudget(1))
    plain = [dataclasses.replace(unsaved[0], id="plain", origin=None)]
    documents = [*unsaved, *deleted, *old, *plain]
    # 実行
    result = narrow_documents(_condition("*", "contains", "zzz"), documents, store, _match)
    # 検証
    assert result == documents


@pytest.fixture
def body_rows(monkeypatch: pytest.MonkeyPatch) -> list[list[RowRef]]:
    """本物の本文の照合を包んで渡された行を記録し、その並びを返す。"""
    calls: list[list[RowRef]] = []
    real = ParseStore.unmatched_bodies

    def recording(self: ParseStore, rows: Sequence[RowRef], word: str) -> set[RowRef]:
        calls.append(list(rows))
        return real(self, rows, word)

    monkeypatch.setattr(ParseStore, "unmatched_bodies", recording)
    return calls


def test_narrow_documents_when_no_body_condition(
    store: ParseStore, body_rows: list[list[RowRef]]
) -> None:
    """本文を参照しない条件では照合しない（正常系）。"""
    # 準備
    documents, save = _build(["{id: a}", "{id: b}"])
    save(store)
    # 実行
    result = narrow_documents(_condition("id", "eq", "a"), documents, store, _match)
    # 検証
    assert result == documents
    assert body_rows == []


def test_narrow_documents_when_and_ordered(
    store: ParseStore, body_rows: list[list[RowRef]]
) -> None:
    """`and` は本文を参照しない子を先に判定する（正常系）。"""
    # 準備
    documents, save = _build(["{id: a, name: x}", "{id: b, name: x}"])
    save(store)
    node = Group.model_validate(
        {"and": [_condition("body", "contains", "x"), _condition("id", "eq", "b")]}
    )
    # 実行
    result = narrow_documents(node, documents, store, _match)
    # 検証
    origin = documents[1].origin
    assert origin is not None
    assert [document.id for document in result] == ["b"]
    assert body_rows == [[origin.body.row]]
