"""書き込みの単体テストが共有する、文書を持つ作業状態と文書の検査の偽物。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.loader import documents_from_text
from project_index.features.sources.types import DocumentTable
from project_index.features.validation.markdown import MarkdownCheck
from project_index.features.write.session import WriteSession
from project_index.shared.deadline import Deadline

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import ServedSource, SourceConfig
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlObject

RULES = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml", writable=True
)
FILES = DocumentTable(
    id="files",
    paths=["files/index.yaml"],
    schema_path="schemas/files.schema.yaml",
    records="files",
    body_file="path",
    writable=True,
)


class FakeChecker:
    """違反を返却せず、検査した文書の ID を記録する文書の検査の偽物。"""

    def __init__(self) -> None:
        self.checked: list[str] = []
        self.deleted: list[str] = []
        self.store = SimpleNamespace(row_schema=self._row_schema)

    def _row_schema(self, _target: object, _kind: str) -> YamlObject:
        return {"type": "object", "properties": {"id": {}, "name": {}}}

    def check(self, _target: object, document: Document, **_kwargs: object) -> list[Violation]:
        self.checked.append(document.id)
        return []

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
    session.deadline = Deadline(limit_sec=32, started=0, clock=lambda: 100 if expired() else 0)


@pytest.fixture
def make_session(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[[dict[str, str]], WriteSession]:
    """種類 rules と files のファイルを書き、その文書を持つ作業状態を作る関数を返す。"""

    def _make(files: dict[str, str]) -> WriteSession:
        root = tmp_path / "sample"
        write_files(root, files)
        source = make_served_source(root=root, config=make_source_config(documents=[RULES, FILES]))
        documents: list[Document] = []
        for path, text in files.items():
            table = {"rules": RULES, "files": FILES}[path.split("/")[0]]
            if path.endswith(".yaml"):
                found, _ = documents_from_text(text, root, path, table, source_id="sample")
                documents.extend(found)

        def load(_target: object) -> SimpleNamespace:
            return SimpleNamespace(documents=documents)

        store = SimpleNamespace(load=load)
        return WriteSession(store=store, target=make_target(source))  # pyright: ignore[reportArgumentType]

    return _make
