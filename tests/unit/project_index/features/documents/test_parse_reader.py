from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import parse_build as parse_build_module
from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.file_contents import WorktreeContents
from project_index.features.documents.parse_database import ParseDatabase, WaitBudget
from project_index.features.documents.parse_reader import ParseReader, ReadFile, ReadItem, log_load
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.parsed import LoadCounts
from project_index.shared.background import BackgroundGate
from project_index.shared.hashing import blob_sha
from tests.unit.project_index.features.documents.conftest import ITEMS, NOTES, RULES, count_rows

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.file_contents import FileContents
    from project_index.features.documents.types import Document

RULE_ITEM = ReadItem("rules/a.yaml", RULES, table_hash(RULES))
NOTES_ITEM = ReadItem("notes/files.yaml", NOTES, table_hash(NOTES))
ITEMS_ITEM = ReadItem("items.yaml", ITEMS, table_hash(ITEMS))

FILES = {
    "rules/a.yaml": "id: a\nname: A\n",
    "notes/files.yaml": "files:\n- path: x.md\n- path: y.md\n- path: z.md\n",
    "notes/x.md": "# X\n",
    "notes/y.md": "# Y\n",
    "notes/z.md": "# Z\n",
}


def _read(
    reader: ParseReader, root: Path, *items: ReadItem, contents: FileContents | None = None
) -> tuple[list[ReadFile], LoadCounts]:
    """作業ツリーのファイルを読み込む。"""
    return reader.read(
        items,
        contents or WorktreeContents(root, use_index=False),
        source_id="sample",
        wait=WaitBudget(1),
    )


def _documents(files: list[ReadFile]) -> list[Document]:
    """読み込んだファイルの文書を並べる。"""
    return [document for file in files for document in file.documents]


def _count_yaml_loads(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """『YAMLの読み込み』を包んで読んだファイルを記録し、その並びを返す。"""
    calls: list[str | None] = []
    real = parse_build_module.load_yaml

    def recording(text: str, *, file: str | None = None) -> object:
        calls.append(file)
        return real(text, file=file)

    monkeypatch.setattr(parse_build_module, "load_yaml", recording)
    return calls


@pytest.fixture
def source_root(tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]) -> Path:
    """1 ファイル 1 文書と、本文のファイルを指す要素 3 件を持つフォルダを返す。"""
    root = tmp_path / "source"
    write_files(root, FILES)
    return root


def test_parse_reader_read_when_stored(
    source_root: Path,
    make_parse_store: Callable[..., ParseStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保存した解析結果を使用する（正常系）。"""
    # 準備
    store = make_parse_store()
    first, _ = _read(ParseReader(store, BackgroundGate()), source_root, RULE_ITEM, NOTES_ITEM)
    calls = _count_yaml_loads(monkeypatch)
    # 実行
    second, counts = _read(ParseReader(store, BackgroundGate()), source_root, RULE_ITEM, NOTES_ITEM)
    # 検証
    assert counts == LoadCounts(stored=4)
    assert _documents(second) == _documents(first)
    assert calls == []


def test_parse_reader_read_when_shared(
    tmp_path: Path,
    source_root: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_parse_store: Callable[..., ParseStore],
) -> None:
    """保持している解析結果を共有する（正常系）。"""
    # 準備
    other = tmp_path / "other"
    write_files(other, FILES)
    reader = ParseReader(make_parse_store(), BackgroundGate())
    first, _ = _read(reader, source_root, RULE_ITEM, NOTES_ITEM)
    # 実行
    second, counts = _read(reader, other, RULE_ITEM, NOTES_ITEM)
    # 検証
    pairs = list(zip(_documents(first), _documents(second), strict=True))
    assert counts == LoadCounts(shared=4)
    assert [a.data is b.data and a.body is b.body for a, b in pairs] == [True] * 4


def test_parse_reader_read_when_table_changed(
    source_root: Path, make_parse_store: Callable[..., ParseStore]
) -> None:
    """行の定義が違っても、内容が同じ値を共有する（正常系）。"""
    # 準備
    reader = ParseReader(make_parse_store(), BackgroundGate())
    same_metadata = RULES.model_copy(update={"title": "別の題名"})
    other_metadata = RULES.model_copy(update={"metadata": {"name": "id"}})
    first, _ = _read(reader, source_root, RULE_ITEM)
    # 実行
    same, _ = _read(
        reader, source_root, ReadItem("rules/a.yaml", same_metadata, table_hash(same_metadata))
    )
    other, _ = _read(
        reader, source_root, ReadItem("rules/a.yaml", other_metadata, table_hash(other_metadata))
    )
    # 検証
    values = [files[0].parsed.entries[0].document for files in (first, same, other)]
    assert len({value.key for value in values}) == 3
    assert all(value.data is values[0].data for value in values)
    assert values[1].metadata is values[0].metadata
    assert values[2].metadata["name"] == "a"


def test_parse_reader_read_when_one_element_changed(
    source_root: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_parse_store: Callable[..., ParseStore],
) -> None:
    """変わった要素のみを解析した件数にする（正常系）。"""
    # 準備
    reader = ParseReader(make_parse_store(), BackgroundGate())
    first, _ = _read(reader, source_root, NOTES_ITEM)
    write_files(
        source_root,
        {
            "notes/files.yaml": "files:\n- path: x.md\n  name: 変更\n- path: y.md\n- path: z.md\n",
            "notes/y.md": "# Y2\n",
        },
    )
    # 実行
    second, counts = _read(reader, source_root, NOTES_ITEM)
    # 検証
    assert len(_documents(first)) == 3
    assert counts == LoadCounts(parsed=2, shared=1)
    assert [document.body for document in _documents(second)] == ["# X\n", "# Y2\n", "# Z\n"]


def test_parse_reader_read_when_many_elements(
    source_root: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_parse_store: Callable[..., ParseStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保存先の読み取りの回数が、要素の数に比例しない（正常系）。"""
    # 準備
    calls: list[int] = []
    real = ParseDatabase.read

    def recording[T](
        self: ParseDatabase, run: Callable[[sqlite3.Connection, int], T], default: T
    ) -> T:
        calls.append(1)
        return real(self, run, default)

    store = make_parse_store()
    monkeypatch.setattr(ParseDatabase, "read", recording)
    reads: list[int] = []
    # 実行
    for count in (3, 300):
        items = [f"- id: a{count}-{index}\n" for index in range(count)]
        write_files(source_root, {"items.yaml": "items:\n" + "".join(items)})
        _read(ParseReader(store, BackgroundGate()), source_root, ITEMS_ITEM)
        items[0] = f"- id: changed-{count}\n"
        write_files(source_root, {"items.yaml": "items:\n" + "".join(items)})
        calls.clear()
        _, counts = _read(ParseReader(store, BackgroundGate()), source_root, ITEMS_ITEM)
        reads.append(len(calls))
        assert counts == LoadCounts(parsed=1, stored=count - 1)
    # 検証
    assert reads[1] == reads[0]


def _delete_one(store: ParseStore, table: str) -> None:
    """テーブルの最も早い番号の行を 1 件削除する。"""

    def run(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute(f"DELETE FROM {table} WHERE id = (SELECT min(id) FROM {table})")  # noqa: S608

    assert store.database.write(run, WaitBudget(1)) == "done"


def test_parse_reader_read_when_document_pruned(
    source_root: Path, make_parse_store: Callable[..., ParseStore]
) -> None:
    """指す先が無ければ解析し直す（正常系）。"""
    # 準備
    store = make_parse_store()
    first, _ = _read(ParseReader(store, BackgroundGate()), source_root, RULE_ITEM, NOTES_ITEM)
    _delete_one(store, "parsed_documents")
    # 実行
    second, _ = _read(ParseReader(store, BackgroundGate()), source_root, RULE_ITEM, NOTES_ITEM)
    # 検証
    assert _documents(second) == _documents(first)
    assert count_rows(store, "parsed_documents") == 4


@dataclass
class _ChangedContents:
    """`sha` の後にファイルが書き換えられた内容の偽物。"""

    before: bytes
    after: bytes

    def sha(self, path: str) -> str:
        return blob_sha(self.before)

    def read(self, path: str) -> bytes:
        return self.after

    def body_sha(self, path: str) -> str | None:
        return None

    def read_body(self, path: str) -> bytes | None:
        return None


def test_parse_reader_read_when_changed_after_sha(
    tmp_path: Path, make_parse_store: Callable[..., ParseStore]
) -> None:
    """SHA を求めた後の書き換えを、新しい内容の鍵で保存する（正常系）。"""
    # 準備
    reader = ParseReader(make_parse_store(), BackgroundGate())
    contents = _ChangedContents(before=b"id: old\n", after=b"id: new\n")
    # 実行
    files, _ = _read(reader, tmp_path, RULE_ITEM, contents=contents)
    # 検証
    assert [document.id for document in _documents(files)] == ["new"]
    assert files[0].parsed.key.content_sha == blob_sha(b"id: new\n")
    assert set(reader.store.find_files([files[0].parsed.key])) == {files[0].parsed.key}


def test_parse_reader_read_when_body_missing(
    source_root: Path,
    make_parse_store: Callable[..., ParseStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """無い本文のファイルを毎回解析しない（正常系）。"""
    # 準備
    (source_root / "notes" / "files.yaml").write_text("files:\n- path: none.md\n", encoding="utf-8")
    reader = ParseReader(make_parse_store(), BackgroundGate())
    calls = _count_yaml_loads(monkeypatch)
    # 実行
    first, _ = _read(reader, source_root, NOTES_ITEM)
    second, _ = _read(reader, source_root, NOTES_ITEM)
    # 検証
    reasons = [[problem.reason for problem in files[0].problems] for files in (first, second)]
    assert reasons == [["missing_body_file"], ["missing_body_file"]]
    assert len(calls) == 1


def test_parse_reader_read_when_store_unavailable(
    source_root: Path, make_parse_store: Callable[..., ParseStore]
) -> None:
    """保存先を使用できなくても読み込む（正常系）。"""
    # 準備
    unavailable = ParseReader(ParseStore(ParseDatabase(None)), BackgroundGate())
    stored, _ = _read(
        ParseReader(make_parse_store(), BackgroundGate()), source_root, RULE_ITEM, NOTES_ITEM
    )
    # 実行
    files, counts = _read(unavailable, source_root, RULE_ITEM, NOTES_ITEM)
    # 検証
    assert counts == LoadCounts(parsed=4)
    assert _documents(files) == _documents(stored)


@pytest.mark.parametrize(
    ("item", "text"),
    [
        pytest.param(RULE_ITEM, "id: a\nname: A\n", id="file"),
        pytest.param(ITEMS_ITEM, "items:\n- id: a\n- id: b\n", id="elements"),
    ],
)
def test_parse_reader_read_when_own_body_pruned(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_parse_store: Callable[..., ParseStore],
    item: ReadItem,
    text: str,
) -> None:
    """自身の本文のみが無ければ解析し直す（正常系）。"""
    # 準備
    root = tmp_path / "source"
    write_files(root, {item.path: text})
    store = make_parse_store()
    first, _ = _read(ParseReader(store, BackgroundGate()), root, item)
    rows = count_rows(store, "parsed_bodies")
    _delete_one(store, "parsed_bodies")
    # 実行
    second, counts = _read(ParseReader(store, BackgroundGate()), root, item)
    # 検証
    assert _documents(second) == _documents(first)
    assert second[0].problems == []
    assert counts.parsed >= 1
    assert count_rows(store, "parsed_bodies") == rows


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        pytest.param(False, [], id="again"),
        pytest.param(
            True,
            [
                "文書を読み込んだ（place=folder source=s path=/x parsed=0 stored=0 shared=0 sec=0.3）"
            ],
            id="first",
        ),
    ],
)
def test_log_load_when_nothing_loaded(
    caplog: pytest.LogCaptureFixture, *, first: bool, expected: list[str]
) -> None:
    """2 回目以降で新たに読み込んだ文書が無ければ残さない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    # 実行
    log_load("folder", "s", "/x", LoadCounts(), 0.3, first=first)
    # 検証
    assert [record.getMessage() for record in caplog.records] == expected
