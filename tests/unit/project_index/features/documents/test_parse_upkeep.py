from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing
from typing import TYPE_CHECKING

from project_index.features.documents import parse_store as parse_store_module
from project_index.features.documents import parse_upkeep as parse_upkeep_module
from project_index.features.documents.parse_database import ParseDatabase, WaitBudget
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.parse_upkeep import ParseUpkeep
from project_index.features.documents.parsed import ParsedBody
from project_index.shared.hashing import blob_sha
from tests.unit.project_index.features.documents.conftest import count_rows

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from project_index.features.documents.parsed import ParsedFile, RowRef, Table


def _upkeep(
    store: ParseStore, limit_bytes: int, live: dict[Table, set[RowRef]] | None = None
) -> ParseUpkeep:
    """保持している行を `live` にした手入れを作る。"""
    return ParseUpkeep(
        store,
        limit_bytes,
        live_rows=lambda: live or {},
        take_schema_results=dict[str, str | None],
    )


def _bodies(prefix: str, count: int) -> list[ParsedBody]:
    """100 KB の、互いに違う本文を作る。"""
    texts = [f"{prefix}{index}".ljust(100_000, "x") for index in range(count)]
    return [ParsedBody(sha=blob_sha(text.encode()), text=text) for text in texts]


def _rows(bodies: list[ParsedBody]) -> set[RowRef]:
    """保存した本文の行を集める。"""
    return {body.row for body in bodies if body.row is not None}


def test_parse_upkeep_start_when_busy(
    make_parse_store: Callable[..., ParseStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """検査の終了の後に始める（正常系）。"""
    # 準備
    monkeypatch.setattr(parse_upkeep_module, "READY_POLL_SEC", 0.01)
    upkeep = _upkeep(make_parse_store(), 1_000_000)
    upkeep.interval = 0.01
    answers = iter([True, True])
    events: list[str] = []
    called = threading.Event()

    def busy() -> bool:
        events.append("busy")
        return next(answers, False)

    def run_once(*, first: bool = False) -> None:
        events.append(f"run first={first}")
        called.set()

    monkeypatch.setattr(upkeep, "run_once", run_once)
    # 実行
    thread = upkeep.start(busy)
    called.wait(5)
    upkeep.stop()
    thread.join(5)
    # 検証
    assert events[:4] == ["busy", "busy", "busy", "run first=True"]
    assert not thread.is_alive()


def test_parse_upkeep_run_once_when_over_limit(
    make_parse_store: Callable[..., ParseStore], caplog: pytest.LogCaptureFixture
) -> None:
    """使用していない解析結果から削除する（正常系）。"""
    # 準備
    store = make_parse_store()
    kept = _bodies("kept", 5)
    unused = _bodies("unused", 5)
    store.save([], [*kept, *unused], WaitBudget(5))

    def age(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute("UPDATE parsed_bodies SET last_used_at = 1000")

    store.database.write(age, WaitBudget(1))
    caplog.set_level(logging.INFO)
    upkeep = _upkeep(store, 1_500_000, {"parsed_bodies": _rows(kept)})
    # 実行
    upkeep.run_once(first=True)
    # 検証
    logs = [r.getMessage() for r in caplog.records if "解析結果を削除した" in r.getMessage()]
    assert set(store.find_bodies([body.sha for body in kept])) == {body.sha for body in kept}
    assert len(store.find_bodies([body.sha for body in unused])) < 5
    assert len(logs) == 1
    assert "limit_mb=1.43" in logs[0]
    assert store.database.file_bytes() <= 1_500_000


def test_parse_upkeep_run_once_when_not_changed(
    make_parse_store: Callable[..., ParseStore],
    make_parsed: Callable[..., ParsedFile],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保存が無ければ容量を確認しない（正常系）。"""
    # 準備
    store = make_parse_store()
    store.save([make_parsed("id: a\n")], [], WaitBudget(1))
    upkeep = _upkeep(store, 100_000_000)
    calls: list[int] = []
    real = ParseDatabase.file_bytes

    def recording(self: ParseDatabase) -> int:
        size = real(self)
        calls.append(size)
        return size

    monkeypatch.setattr(ParseDatabase, "file_bytes", recording)
    upkeep.run_once(first=True)
    first_calls = len(calls)
    calls.clear()
    # 実行
    upkeep.run_once()
    # 検証
    assert first_calls >= 1
    assert calls == []


def test_parse_upkeep_run_once_when_reopened(
    tmp_path: Path, make_parsed: Callable[..., ParsedFile]
) -> None:
    """使用できる状態に戻ったら保存を始める（正常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    path.mkdir()
    database = ParseDatabase(path)
    opened = database.open()
    store = ParseStore(database)
    path.rmdir()
    # 実行
    _upkeep(store, 100_000_000).run_once()
    result = store.save([make_parsed("id: a\n")], [], WaitBudget(1))
    # 検証
    assert opened is False
    assert path.is_file()
    assert result == "done"
    assert count_rows(store, "parsed_files") == 1


def test_parse_upkeep_run_once_when_schema_results_not_saved(
    tmp_path: Path, make_parse_store: Callable[..., ParseStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """保存できなかったスキーマの検査結果を、次の間隔で保存する（正常系）。"""
    # 準備
    monkeypatch.setattr(parse_store_module, "UPKEEP_WAIT_SEC", 0.01)
    store = make_parse_store()
    taken: list[dict[str, str | None]] = [{"0a": None}, {"0b": "違反"}]
    upkeep = ParseUpkeep(
        store, 100_000_000, live_rows=dict, take_schema_results=lambda: taken.pop(0)
    )
    path = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        upkeep.run_once()
        writer.execute("ROLLBACK")
    during = store.schema_results()
    # 実行
    upkeep.run_once()
    # 検証
    assert during == {}
    assert store.schema_results() == {"0a": None, "0b": "違反"}


def test_parse_upkeep_run_once_when_shrink_incomplete(
    tmp_path: Path, make_parse_store: Callable[..., ParseStore]
) -> None:
    """返却を途中で終えたら、保存が無くても次の間隔で再び返却する（正常系）。"""
    # 準備
    store = make_parse_store()
    store.save([], _bodies("x", 10), WaitBudget(5))

    def delete(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute("DELETE FROM parsed_bodies WHERE id > 1")

    store.database.write(delete, WaitBudget(1))
    upkeep = _upkeep(store, 1_000_000)
    path = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM meta").fetchone()
        upkeep.run_once()
        during = store.database.file_bytes()
    # 実行
    upkeep.run_once()
    # 検証
    assert during > 1_000_000
    assert store.database.file_bytes() <= 1_000_000
