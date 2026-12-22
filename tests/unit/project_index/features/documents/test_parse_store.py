from __future__ import annotations

import gc
import pickle
import sqlite3
from contextlib import closing
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal, cast

import pytest

from project_index.features.documents.parse_database import ParseDatabase, WaitBudget
from project_index.features.documents.parsed import ParsedBody
from project_index.shared.hashing import blob_sha
from tests.unit.project_index.features.documents.conftest import ITEMS, NOTES, count_rows

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.parse_store import ParseStore
    from project_index.features.documents.parsed import ParsedFile


def _recreate(store: ParseStore) -> None:
    """破損のエラーを起こして、保存先を再作成する。"""

    def corrupt(_connection: sqlite3.Connection, _generation: int) -> None:
        error = sqlite3.DatabaseError("injected")
        error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise error

    store.database.read(corrupt, None)


def _execute(store: ParseStore, sql: str, *values: object) -> None:
    """保存先に SQL を 1 つ実行する。"""

    def run(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute(sql, values)

    assert store.database.write(run, WaitBudget(1)) == "done"


def _bodies(count: int, size: int) -> list[ParsedBody]:
    """`size` 文字の、互いに違う本文を作る。"""
    texts = [str(index).ljust(size, "x") for index in range(count)]
    return [ParsedBody(sha=blob_sha(text.encode()), text=text) for text in texts]


TYPED = """\
items:
  - id: a
    day: 2026-01-02
    at: 2026-01-02T03:04:05+09:00
    names: !!set {x, y}
    1: one
    first: &shared [p, q]
    second: *shared
  - id: b
"""


def test_parse_store_save(
    make_parse_store: Callable[..., ParseStore], make_parsed: Callable[..., ParsedFile]
) -> None:
    """保存した解析結果を同じ値と型で取得する（正常系）。"""
    # 準備
    store = make_parse_store()
    file = make_parsed(TYPED, ITEMS, path="items.yaml")
    documents = [entry.document for entry in file.entries]
    # 実行
    result = store.save([file], [], WaitBudget(1))
    # 検証
    found = store.find_files([file.key])[file.key]
    values = store.find_documents([document.key for document in documents])
    first = values[documents[0].key]
    own = documents[0].own_body
    assert result == "done"
    assert found.entries == ((0, documents[0].key.element_hash), (1, documents[1].key.element_hash))
    assert first.data == documents[0].data
    assert first.metadata == documents[0].metadata
    assert list(first.data) == list(documents[0].data)
    assert type(first.data["day"]) is date
    assert isinstance(first.data["at"], datetime)
    assert first.data["first"] is first.data["second"]
    assert own is not None
    assert store.find_bodies([own.sha])[own.sha].text == own.text


def test_parse_store_save_when_one_element_changed(
    make_parse_store: Callable[..., ParseStore], make_parsed: Callable[..., ParsedFile]
) -> None:
    """変わった要素のみを追加する（正常系）。"""
    # 準備
    store = make_parse_store()
    before = make_parsed("items:\n- id: a\n- id: b\n- id: c\n", ITEMS, path="items.yaml")
    after = make_parsed("items:\n- id: a\n- id: b2\n- id: c\n", ITEMS, path="items.yaml")
    store.save([before], [], WaitBudget(1))
    # 実行
    store.save([after], [], WaitBudget(1))
    # 検証
    assert count_rows(store, "parsed_documents") == 4
    assert count_rows(store, "parsed_files") == 2


def test_parse_store_save_when_timeout(
    tmp_path: Path,
    make_parse_store: Callable[..., ParseStore],
    make_parsed: Callable[..., ParsedFile],
) -> None:
    """残りを後から保存する（正常系）。"""
    # 準備
    store = make_parse_store()
    rule = make_parsed("id: a\n")
    notes = make_parsed("files:\n- path: x.md\n- path: y.md\n", NOTES, path="notes/files.yaml")
    bodies = _bodies(2, 10)
    path = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        # 実行
        result = store.save([rule, notes], bodies, WaitBudget(0.01), defer=True)
    rows_before = count_rows(store, "parsed_files")
    store.save_pending()
    # 検証
    keys = [entry.document.key for file in (rule, notes) for entry in file.entries]
    assert result == "timeout"
    assert rows_before == 0
    assert set(store.find_files([rule.key, notes.key])) == {rule.key, notes.key}
    assert set(store.find_documents(keys)) == set(keys)
    assert set(store.find_bodies([body.sha for body in bodies])) == {body.sha for body in bodies}
    assert count_rows(store, "parsed_bodies") == 3


def test_parse_store_save_when_pending_released(
    tmp_path: Path,
    make_parse_store: Callable[..., ParseStore],
    make_parsed: Callable[..., ParsedFile],
) -> None:
    """破棄された解析結果は保存しない（正常系）。"""
    # 準備
    store = make_parse_store()
    file = make_parsed("id: a\n")
    path = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        store.save([file], [], WaitBudget(0.01), defer=True)
    del file
    gc.collect()
    # 実行
    store.save_pending()
    # 検証
    assert count_rows(store, "parsed_files") == 0
    assert count_rows(store, "parsed_documents") == 0


def test_parse_store_save_when_recreated(
    make_parse_store: Callable[..., ParseStore], make_parsed: Callable[..., ParsedFile]
) -> None:
    """保存先の再作成の後は保存し直す（正常系）。"""
    # 準備
    store = make_parse_store()
    file = make_parsed("id: a\n")
    store.save([file], [], WaitBudget(1))
    _recreate(store)
    # 実行
    result = store.save([file], [], WaitBudget(1))
    # 検証
    assert result == "done"
    assert count_rows(store, "parsed_files") == 1
    assert file.row is not None
    assert file.row.generation == store.database.generation


def test_parse_store_save_when_recreated_after_commit(
    make_parse_store: Callable[..., ParseStore],
    make_parsed: Callable[..., ParsedFile],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`COMMIT` の直後の再作成で、前の番号に新しい世代を付けない（正常系）。"""
    # 準備
    store = make_parse_store()
    file = make_parsed("id: a\n")
    real = ParseDatabase.write

    def recreate_after(
        self: ParseDatabase, run: Callable[[sqlite3.Connection, int], None], wait: WaitBudget
    ) -> Literal["done", "timeout", "failed"]:
        result = real(self, run, wait)
        _recreate(store)
        return result

    monkeypatch.setattr(ParseDatabase, "write", recreate_after)
    # 実行
    store.save([file], [], WaitBudget(1))
    first = file.row
    generation = store.database.generation
    monkeypatch.setattr(ParseDatabase, "write", real)
    store.save([file], [], WaitBudget(1))
    # 検証
    assert first is None or first.generation != generation
    assert count_rows(store, "parsed_files") == 1
    assert count_rows(store, "parsed_documents") == 1


def test_parse_store_unmatched_documents_when_row_deleted(
    make_parse_store: Callable[..., ParseStore], make_parsed: Callable[..., ParsedFile]
) -> None:
    """削除された行を含めない（正常系）。"""
    # 準備
    store = make_parse_store()
    file = make_parsed("items:\n- id: a\n- id: b\n", ITEMS, path="items.yaml")
    store.save([file], [], WaitBudget(1))
    rows = [entry.document.row for entry in file.entries]
    assert rows[0] is not None
    assert rows[1] is not None
    _execute(store, "DELETE FROM parsed_documents WHERE id = ?", rows[0].id)
    # 実行
    result = store.unmatched_documents([rows[0], rows[1]], "zzz")
    # 検証
    assert result == {rows[1]}


def test_parse_store_unmatched_documents_when_recreated(
    make_parse_store: Callable[..., ParseStore], make_parsed: Callable[..., ParsedFile]
) -> None:
    """前の世代の行を含めない（正常系）。"""
    # 準備
    store = make_parse_store()
    before = make_parsed("id: word\n")
    store.save([before], [], WaitBudget(1))
    old = before.entries[0].document.row
    _recreate(store)
    after = make_parsed("id: other\n")
    store.save([after], [], WaitBudget(1))
    new = after.entries[0].document.row
    assert old is not None
    assert new is not None
    # 実行
    result = store.unmatched_documents([old], "word")
    # 検証
    assert new.id == old.id
    assert result == set()


@pytest.fixture
def aged_store(make_parse_store: Callable[..., ParseStore]) -> tuple[ParseStore, list[ParsedBody]]:
    """100 KB の本文 10 件を、最終使用日時を 1 秒ずつ変えて保存した保存先と本文を返す。"""
    store = make_parse_store()
    bodies = _bodies(10, 100_000)
    assert store.save([], bodies, WaitBudget(5)) == "done"
    # 番号の順に、最終使用日時を 1 秒ずつ遅くする
    _execute(store, "UPDATE parsed_bodies SET last_used_at = 1000 + id")
    return store, bodies


def test_parse_store_delete_oldest(aged_store: tuple[ParseStore, list[ParsedBody]]) -> None:
    """早い行から上限以下まで削除する（正常系）。"""
    # 準備
    store, bodies = aged_store
    rows = sorted(body.row.id for body in bodies if body.row is not None)
    # 実行
    deleted = store.delete_oldest(500_000)
    # 検証
    found = store.database.read(
        lambda connection, _: cast(
            "list[tuple[int]]", connection.execute("SELECT id FROM parsed_bodies").fetchall()
        ),
        [],
    )
    remaining = [row[0] for row in found]
    assert deleted > 0
    assert store.database.file_bytes() <= 500_000
    assert rows[-1] in remaining
    assert rows[0] not in remaining


def test_parse_store_delete_oldest_when_under_limit(
    aged_store: tuple[ParseStore, list[ParsedBody]],
) -> None:
    """上限以下なら削除しない（正常系）。"""
    # 準備
    store, _ = aged_store
    # 実行
    deleted = store.delete_oldest(100_000_000)
    # 検証
    assert deleted == 0
    assert count_rows(store, "parsed_bodies") == 10


def test_parse_store_delete_oldest_when_write_failed(
    aged_store: tuple[ParseStore, list[ParsedBody]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """書き込めなければ終え、次の間隔で確認する（正常系）。"""
    # 準備
    store, _ = aged_store
    store.take_changed()

    def failed(_self: ParseDatabase, _run: object, _wait: WaitBudget) -> str:
        return "failed"

    monkeypatch.setattr(ParseDatabase, "write", failed)
    # 実行
    deleted = store.delete_oldest(500_000)
    # 検証
    assert deleted == 0
    assert store.take_changed() is True


def test_parse_store_delete_oldest_when_nothing_to_delete(
    make_parse_store: Callable[..., ParseStore],
) -> None:
    """削除する行が無ければ終える（正常系）。"""
    # 準備
    store = make_parse_store()
    # 実行
    deleted = store.delete_oldest(0)
    # 検証
    assert deleted == 0


def test_parse_store_delete_oldest_when_free_pages_over_limit(
    make_parse_store: Callable[..., ParseStore],
) -> None:
    """使用量が上限以下でも空き領域を返却する（正常系）。"""
    # 準備
    store = make_parse_store()
    bodies = _bodies(5, 1_000_000)
    store.save([], bodies, WaitBudget(5))
    assert bodies[0].row is not None
    _execute(store, "DELETE FROM parsed_bodies WHERE id <> ?", bodies[0].row.id)
    limit = 4_000_000
    before = store.database.file_bytes()
    # 実行
    deleted = store.delete_oldest(limit)
    # 検証
    assert before > limit
    assert deleted == 0
    assert count_rows(store, "parsed_bodies") == 1
    assert store.database.file_bytes() <= limit


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(pickle.dumps({"a": [1, 2, 3]})[:-4], id="truncated"),
        pytest.param(b"cno_such_module_422\nThing\n.", id="missing_module"),
        pytest.param(b"not a pickle", id="not_pickle"),
    ],
)
def test_parse_store_find_when_payload_broken(
    make_parse_store: Callable[..., ParseStore],
    make_parsed: Callable[..., ParsedFile],
    caplog: pytest.LogCaptureFixture,
    payload: bytes,
) -> None:
    """復元できない行のみを保存されていないものにし、次の保存で置き換える（正常系）。"""
    # 準備
    text = "items:\n- id: a\n- id: b\n"
    store = make_parse_store()
    file = make_parsed(text, ITEMS, path="items.yaml")
    store.save([file], [], WaitBudget(1))
    keys = [entry.document.key for entry in file.entries]
    row = file.entries[0].document.row
    assert row is not None
    _execute(store, "UPDATE parsed_documents SET payload = ? WHERE id = ?", payload, row.id)
    generation = store.database.generation
    # 実行
    first = store.find_documents(keys)
    store.save([make_parsed(text, ITEMS, path="items.yaml")], [], WaitBudget(1))
    second = store.find_documents(keys)
    # 検証
    assert set(first) == {keys[1]}
    assert caplog.text.count("解析結果を保存できない") == 1
    assert store.database.generation == generation
    assert set(second) == set(keys)
