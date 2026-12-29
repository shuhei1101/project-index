"""書き込みの単体テストが共有する、文書を持つ作業状態と文書の検査の偽物。"""

from __future__ import annotations

from fnmatch import fnmatch
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents.loader import documents_from_text
from project_index.features.documents.types import Document
from project_index.features.sources.types import DocumentTable
from project_index.features.validation.check_slots import CheckSlots
from project_index.features.validation.markdown import MarkdownCheck
from project_index.features.write import document_check as document_check_module
from project_index.features.write.session import WriteSession
from project_index.shared.deadline import Deadline
from tests.unit.project_index.conftest import notes_db_table

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.sources.types import ServedSource, SourceConfig
    from project_index.features.validation.service import DocumentChecker
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlObject

RULES = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml", writable=True
)
# 日時を付けない種類の行（`content` の `replace` を、文字列のまま書き込む）
UNDATED = DocumentTable(
    id="undated",
    paths=["undated/*.yaml"],
    schema_path="schemas/rule.schema.yaml",
    writable=True,
    write_dates=False,
)
FILES = DocumentTable(
    id="files",
    paths=["files/index.yaml"],
    schema_path="schemas/files.schema.yaml",
    records="files",
    body_file="path",
    writable=True,
)

# 同じファイルの 2 つの配列を、それぞれの種類の文書にする行
ITEMS = DocumentTable(
    id="items",
    paths=["lists/index.yaml"],
    schema_path="schemas/item.schema.yaml",
    records="items",
    writable=True,
)
TERMS = DocumentTable(
    id="terms",
    paths=["lists/index.yaml"],
    schema_path="schemas/term.schema.yaml",
    records="terms",
    writable=True,
)

# SQLite の表の行を、読み取り専用の文書にする行
NOTES_DB = notes_db_table()


class FakeChecker:
    """違反を返却せず、検査した文書の ID を記録する文書の検査の偽物。"""

    def __init__(self) -> None:
        self.checked: list[str] = []
        self.deleted: list[str] = []
        self.store = SimpleNamespace(row_schema=self._row_schema)
        self.slots = CheckSlots()
        self.timeout_sec = 10

    def _row_schema(self, _target: object, _kind: str) -> YamlObject:
        return {"type": "object", "properties": {"id": {}, "name": {}}}

    def check(self, _target: object, document: Document, **_kwargs: object) -> list[Violation]:
        self.checked.append(document.id)
        return []

    def check_rules(self, target: object, document: Document, **_kwargs: object) -> list[Violation]:
        return self.check(target, document)

    def check_markdown(self, *_args: object, **_kwargs: object) -> MarkdownCheck:
        return MarkdownCheck(violations=[], unchecked=[], stopped=None)

    def check_batch(
        self, _target: object, documents: list[Document], **_kwargs: object
    ) -> list[list[Violation]]:
        return [[] for _ in documents]

    def check_delete(
        self, _target: object, document: Document, **_kwargs: object
    ) -> list[Violation]:
        self.deleted.append(document.id)
        return []


def expire_when(session: WriteSession, expired: Callable[[], bool]) -> None:
    """`expired` が真になった時点で過ぎる、書き込みの期限を作業状態に付ける。"""
    session.deadline = Deadline(
        limit_sec=32,
        key="timeouts.docs_mcp_write_deadline_sec",
        started=0,
        clock=lambda: 100 if expired() else 0,
    )


def append_element(
    session: WriteSession, table: DocumentTable, path: str, element: YamlObject
) -> Document:
    """違反の無い要素 1 件を `records` の配列へ追加し、その文書を返す。"""
    document, _ = document_check_module.check_and_append(
        session, cast("DocumentChecker", FakeChecker()), table, path, element, bodies={}
    )
    return document


def sqlite_document(doc_id: str, to: str) -> Document:
    """`related` が `to` を指す、SQLite の表の行の文書を返す。"""
    data: YamlObject = {"id": doc_id, "related": [{"to": to, "type": "references"}]}
    return Document(
        id=doc_id,
        kind=NOTES_DB.id,
        source_id="sample",
        path="data/notes.db",
        record_index=0,
        data=data,
        body="",
        body_path=None,
        metadata={**data, "name": doc_id},
        version="000000",
        created=None,
        updated=None,
    )


@pytest.fixture
def make_session(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[..., WriteSession]:
    """種類の行（省くと rules と files）のファイルを書き、その文書と SQLite の行の文書を持つ作業状態を作る関数を返す。"""

    def _make(
        files: dict[str, str],
        tables: Sequence[DocumentTable] = (RULES, FILES),
        sqlite_rows: Sequence[Document] = (),
    ) -> WriteSession:
        root = tmp_path / "sample"
        write_files(root, files)
        source = make_served_source(
            root=root, config=make_source_config(documents=[*tables, NOTES_DB])
        )
        documents: list[Document] = []
        for path, text in files.items():
            for table in tables:
                if fnmatch(path, table.paths[0]):
                    found, _ = documents_from_text(text, root, path, table, source_id="sample")
                    documents.extend(found)
        documents.extend(sqlite_rows)

        def load(_target: object) -> SimpleNamespace:
            return SimpleNamespace(documents=documents)

        store = SimpleNamespace(load=load)
        return WriteSession(store=store, target=make_target(source))  # pyright: ignore[reportArgumentType]

    return _make
