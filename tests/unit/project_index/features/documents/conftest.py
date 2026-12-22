from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents.parse_build import parse_text
from project_index.features.documents.parse_database import ParseDatabase
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.parsed import ParsedFile, ParsedFileKey
from project_index.features.sources.types import DocumentTable
from project_index.shared.hashing import blob_sha

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.parsed import Table

# 1 ファイル 1 文書の行
RULES = DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml")
# 要素を本文にする records の行
ITEMS = DocumentTable(
    id="items", paths=["items.yaml"], schema_path="schemas/rule.schema.yaml", records="items"
)
# 本文のファイルを指す records の行
NOTES = DocumentTable(
    id="notes",
    paths=["notes/files.yaml"],
    schema_path="schemas/rule.schema.yaml",
    records="files",
    body_file="path",
)


@pytest.fixture
def make_parse_store(tmp_path: Path) -> Callable[..., ParseStore]:
    """`tmp_path` のファイルを開いた解析結果の保存先を作る関数を返す（同じ名前なら同じファイル）。"""

    def _make(name: str = "parse-store.sqlite3") -> ParseStore:
        database = ParseDatabase(tmp_path / name)
        database.open()
        return ParseStore(database)

    return _make


@pytest.fixture
def make_parsed() -> Callable[..., ParsedFile]:
    """内容の文字列を解析したファイルの解析結果を作る関数を返す。"""

    def _make(text: str, table: DocumentTable = RULES, *, path: str = "rules/a.yaml") -> ParsedFile:
        key = ParsedFileKey(
            source_id="sample",
            path=path,
            content_sha=blob_sha(text.encode("utf-8")),
            table_hash=table.id,
        )
        return parse_text(text, key, table)

    return _make


def count_rows(store: ParseStore, table: Table) -> int:
    """保存先のテーブルの行の数を返す。"""
    return store.database.read(
        lambda connection, _: cast(
            "tuple[int]",
            connection.execute(f"SELECT count(*) FROM {table}").fetchone(),  # noqa: S608
        )[0],
        -1,
    )
