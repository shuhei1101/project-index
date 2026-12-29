from __future__ import annotations

import logging
import sqlite3
import stat
from contextlib import closing
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents.parse_database import ParseDatabase, WaitBudget

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

INSERT_BODY = (
    "INSERT INTO parsed_bodies(content_sha, text, match_text, last_used_at) VALUES (?, ?, ?, 0)"
)


@pytest.fixture
def database(tmp_path: Path) -> ParseDatabase:
    """`tmp_path` に作成して開いた保存先のファイルを返す。"""
    opened = ParseDatabase(tmp_path / "parse-store.sqlite3")
    opened.open()
    return opened


def _pragma(database: ParseDatabase, name: str) -> object:
    """PRAGMA の値を返す。"""
    return database.read(
        lambda connection, _: cast(
            "tuple[object]", connection.execute(f"PRAGMA {name}").fetchone()
        )[0],
        None,
    )


def _count(database: ParseDatabase, table: str) -> int:
    """テーブルの行の数を返す。"""
    return database.read(
        lambda connection, _: cast(
            "tuple[int]",
            connection.execute(f"SELECT count(*) FROM {table}").fetchone(),  # noqa: S608
        )[0],
        -1,
    )


def _add_body(database: ParseDatabase, sha: bytes, text: str) -> str:
    """本文を 1 行保存する。"""

    def run(connection: sqlite3.Connection, _: int) -> None:
        connection.execute(INSERT_BODY, (sha, text, text))

    return database.write(run, WaitBudget(1))


def _error(code: int, kind: type[sqlite3.Error] = sqlite3.DatabaseError) -> sqlite3.Error:
    """エラーコードを持つ SQLite の例外を作る。"""
    error = kind("injected")
    error.sqlite_errorcode = code
    return error


def _raising(error: Exception) -> Callable[[sqlite3.Connection, int], str]:
    """例外を送出する読み取りの関数を作る。"""

    def run(_connection: sqlite3.Connection, _generation: int) -> str:
        raise error

    return run


def test_parse_database_open_when_missing(tmp_path: Path) -> None:
    """無ければ作成する（正常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    database = ParseDatabase(path)
    # 実行
    result = database.open()
    # 検証
    assert result is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _pragma(database, "auto_vacuum") == 2
    assert _pragma(database, "journal_mode") == "wal"
    assert _count(database, "meta") == 4


@pytest.mark.parametrize("name", ["format", "unicode", "ruamel.yaml", "ruamel.yaml.clib"])
def test_parse_database_open_when_version_mismatch(
    tmp_path: Path, database: ParseDatabase, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    """形式の値が違えば再作成する（正常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    _add_body(database, b"a" * 20, "x")
    database.close()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE meta SET value = 'old-value' WHERE key = ?", (name,))
    caplog.set_level(logging.INFO)
    reopened = ParseDatabase(path)
    # 実行
    result = reopened.open()
    # 検証
    assert result is True
    assert _count(reopened, "parsed_bodies") == 0
    records = [r for r in caplog.records if "解析結果の保存先を再作成した" in r.getMessage()]
    assert [record.levelno for record in records] == [logging.INFO]
    assert "reason=version" in records[0].getMessage()
    assert name in records[0].getMessage()
    assert "old-value" in records[0].getMessage()


def test_parse_database_open_when_not_sqlite(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """SQLite でないファイルを再作成する（正常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    path.write_text("not a database", encoding="utf-8")
    database = ParseDatabase(path)
    # 実行
    result = database.open()
    # 検証
    assert result is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "reason=broken" in warnings[0].getMessage()


def test_parse_database_open_when_directory(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """作成できなければ使用しない状態にする（異常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    path.mkdir()
    (path / "keep.txt").write_text("keep", encoding="utf-8")
    database = ParseDatabase(path)
    # 実行
    result = database.open()
    # 検証
    assert result is False
    assert caplog.text.count("解析結果を保存できない") == 1
    assert (path / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize(
    "code",
    [
        pytest.param(sqlite3.SQLITE_NOTADB, id="notadb"),
        pytest.param(sqlite3.SQLITE_CORRUPT, id="corrupt"),
        pytest.param(sqlite3.SQLITE_CORRUPT_INDEX, id="corrupt_index"),
    ],
)
def test_parse_database_read_when_corrupt(database: ParseDatabase, code: int) -> None:
    """破損のエラーコードで再作成し、既定の値を返却する（正常系）。"""
    # 準備
    before = database.generation
    # 実行
    result = database.read(_raising(_error(code)), "fallback")
    # 検証
    assert result == "fallback"
    assert database.generation == before + 1
    assert _count(database, "meta") == 4


def test_parse_database_read_when_other_error(
    database: ParseDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """破損でないエラーは再作成せず、同じ理由の警告を繰り返さない（正常系）。"""
    # 準備
    before = database.generation
    failing = _raising(_error(sqlite3.SQLITE_IOERR, sqlite3.OperationalError))
    # 実行
    results = [database.read(failing, "fallback"), database.read(failing, "fallback")]
    # 検証
    assert results == ["fallback", "fallback"]
    assert database.generation == before
    assert caplog.text.count("解析結果を保存できない") == 1


def test_parse_database_write_when_locked(
    tmp_path: Path, database: ParseDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """ほかの接続のロックを残り時間まで待つ（正常系）。"""
    # 準備
    wait = WaitBudget(0.05)
    with closing(sqlite3.connect(tmp_path / "parse-store.sqlite3", isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        # 実行
        result = database.write(lambda _connection, _generation: None, wait)
    # 検証
    assert result == "timeout"
    assert wait.seconds == 0
    assert "解析結果を保存できない" not in caplog.text


def test_parse_database_write_when_failed(
    database: ParseDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """失敗したら元に戻す（異常系）。"""

    # 準備
    def run(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute(INSERT_BODY, (b"a" * 20, "x", "x"))
        raise _error(sqlite3.SQLITE_FULL, sqlite3.OperationalError)

    # 実行
    result = database.write(run, WaitBudget(1))
    # 検証
    assert result == "failed"
    assert _count(database, "parsed_bodies") == 0
    assert caplog.text.count("解析結果を保存できない") == 1


@pytest.fixture
def mostly_deleted(database: ParseDatabase) -> ParseDatabase:
    """1 MB の本文を 5 行保存し、4 行を削除した保存先のファイルを返す。"""

    def fill(connection: sqlite3.Connection, _generation: int) -> None:
        connection.executemany(
            INSERT_BODY, [(bytes([index]) * 20, "x" * 1_000_000, "") for index in range(5)]
        )

    def delete(connection: sqlite3.Connection, _generation: int) -> None:
        connection.execute("DELETE FROM parsed_bodies WHERE content_sha <> ?", (b"\x00" * 20,))

    assert database.write(fill, WaitBudget(5)) == "done"
    assert database.write(delete, WaitBudget(5)) == "done"
    return database


def test_parse_database_shrink(mostly_deleted: ParseDatabase) -> None:
    """削除した分のファイルを縮める（正常系）。"""
    # 準備
    before = mostly_deleted.file_bytes()
    # 実行
    result = mostly_deleted.shrink()
    # 検証
    assert result is True
    assert mostly_deleted.file_bytes() * 2 < before
    assert _count(mostly_deleted, "parsed_bodies") == 1


def test_parse_database_shrink_when_reading(tmp_path: Path, mostly_deleted: ParseDatabase) -> None:
    """途中で終えたことを返却する（正常系）。"""
    # 準備
    path = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM meta").fetchone()
        # 実行
        first = mostly_deleted.shrink()
    second = mostly_deleted.shrink()
    # 検証
    assert first is False
    assert second is True
    assert (tmp_path / "parse-store.sqlite3-wal").stat().st_size == 0
