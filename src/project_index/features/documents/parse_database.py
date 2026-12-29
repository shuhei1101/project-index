"""解析結果の保存先のファイルの作成・再作成・接続・ロックの待ち・大きさの縮小。"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import sqlite3
import threading
import time
import unicodedata
import weakref
from importlib import metadata
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

from project_index.shared.timeouts import current_timeouts

logger = logging.getLogger(__name__)

# テーブルの構造・保存する値・解析と正規化の処理の結果が変わる変更で増やす
STORE_FORMAT = "1"
# 使用していない接続を保持する数（1 接続のページのキャッシュは最大 2 MB）
IDLE_CONNECTIONS = 4
# 空き領域の 1 回の返却のページの数
VACUUM_PAGES = 2000
STORE_SCHEMA = """
CREATE TABLE meta (key TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE parsed_bodies (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  content_sha BLOB NOT NULL UNIQUE,
  text TEXT,
  match_text TEXT,
  last_used_at INTEGER NOT NULL
);
CREATE INDEX parsed_bodies_last_used_at_idx ON parsed_bodies(last_used_at);
CREATE TABLE parsed_documents (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  key BLOB NOT NULL UNIQUE,
  payload BLOB NOT NULL,
  match_text TEXT NOT NULL,
  last_used_at INTEGER NOT NULL
);
CREATE INDEX parsed_documents_last_used_at_idx ON parsed_documents(last_used_at);
CREATE TABLE document_versions (
  document_id INTEGER NOT NULL REFERENCES parsed_documents(id) ON DELETE CASCADE,
  body_sha BLOB NOT NULL,
  version TEXT NOT NULL,
  PRIMARY KEY (document_id, body_sha)
) WITHOUT ROWID;
CREATE TABLE parsed_files (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  key BLOB NOT NULL UNIQUE,
  entries BLOB NOT NULL,
  problems BLOB NOT NULL,
  last_used_at INTEGER NOT NULL
);
CREATE INDEX parsed_files_last_used_at_idx ON parsed_files(last_used_at);
CREATE TABLE schema_checks (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  schema_hash BLOB NOT NULL UNIQUE,
  violation TEXT,
  last_used_at INTEGER NOT NULL
);
CREATE INDEX schema_checks_last_used_at_idx ON schema_checks(last_used_at);
"""

# 拡張エラーコードの下位 8 ビットが基本のエラーコード
_PRIMARY_CODE = 0xFF
_BROKEN_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

type WriteResult = Literal["done", "timeout", "failed"]


def store_format() -> dict[str, str]:
    """保存先の `meta` と比べる値を返却する。"""
    return {
        "format": STORE_FORMAT,
        "unicode": unicodedata.unidata_version,
        "ruamel.yaml": _package_version("ruamel.yaml"),
        "ruamel.yaml.clib": _package_version("ruamel.yaml.clib"),
    }


def _package_version(name: str) -> str:
    """インストール済みのバージョンを返却する（無ければ空の文字列）。"""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def _primary_code(error: Exception) -> int | None:
    """SQLite の例外の基本のエラーコードを返却する（SQLite の例外でなければ `None`）。"""
    code = getattr(error, "sqlite_errorcode", None)
    return code & _PRIMARY_CODE if isinstance(code, int) else None


class WaitBudget:
    """1 回の読み込みか書き込みで、保存先のロックを待つ時間の合計を数える。"""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def spend(self, elapsed: float) -> None:
        """待った秒数を残りから差し引く。"""
        self.seconds = max(0.0, self.seconds - elapsed)


class ParseDatabase:
    """保存先のファイルを開き、読み取りと書き込みの失敗を呼び出し元に送らずに扱う。"""

    def __init__(self, path: Path | None) -> None:
        # `None` は保存しない
        self.path = path
        self.generation = 0
        # （世代, 接続）。世代が違う接続は使用せずに閉じる
        self._idle: list[tuple[int, sqlite3.Connection]] = []
        # 閉じずに捨てられた場合も、使用していない接続を閉じる
        weakref.finalize(self, _close_connections, self._idle)
        # `_idle`・`generation`・`_opened`・`_warned` の読み書きを守る
        self._guard = threading.Lock()
        # プロセスの中の書き込みを 1 つずつにする
        self._writing = threading.Lock()
        self._opened = False
        # 警告のログに残した例外の種類と内容
        self._warned: str | None = None

    def open(self) -> bool:
        """保存先を開き、無ければ作成し、形式が一致しないか破損していれば再作成する。"""
        path = self.path
        if path is None:
            return False
        try:
            with self._guard:
                if not self._opened:
                    self._open(path)
                    self._opened = True
        except (OSError, sqlite3.Error) as error:
            self.warn(error)
            return False
        return True

    def read[T](self, run: Callable[[sqlite3.Connection, int], T], fallback: T) -> T:
        """接続を 1 つ使用して読み取り、失敗したら既定の値を返却する。"""
        generation = self.generation
        try:
            taken = self._take()
            if taken is None:
                return fallback
            generation, connection = taken
            with self._returning(generation, connection):
                return run(connection, generation)
        except (OSError, sqlite3.Error) as error:
            self._fail(error, generation)
            return fallback

    def write(
        self, run: Callable[[sqlite3.Connection, int], object], wait: WaitBudget
    ) -> WriteResult:
        """残り時間の中でロックを取得し、1 つのトランザクションで書き込む。"""
        started = time.monotonic()
        acquired = self._writing.acquire(timeout=wait.seconds)
        wait.spend(time.monotonic() - started)
        if not acquired:
            return "timeout"
        try:
            return self._write(run, wait)
        finally:
            self._writing.release()

    def used_bytes(self) -> int:
        """保存先のファイルのうち、空き領域を除いた大きさを返却する（読み取れなければ 0）。"""
        return self.read(
            lambda connection, _: (
                (_pragma(connection, "page_count") - _pragma(connection, "freelist_count"))
                * _pragma(connection, "page_size")
            ),
            0,
        )

    def file_bytes(self) -> int:
        """保存先と `-wal` のファイルの大きさの和を返却する（無いファイルは 0）。"""
        return sum(path.stat().st_size for path in self._paths()[:2] if path.is_file())

    def shrink(self) -> bool:
        """空き領域を小分けにディスクへ返却して `-wal` を切り詰め、全て終えたかを返却する。"""
        vacuum = f"PRAGMA incremental_vacuum({VACUUM_PAGES})"
        free = self._free_pages()
        while free:
            # 1 行ずつページを返却するため、最後の行まで進める
            result = self.write(
                lambda connection, _: connection.execute(vacuum).fetchall(),
                WaitBudget(current_timeouts().parse_store_upkeep_sec),
            )
            remaining = self._free_pages()
            # 書き込めないか、減らない: 次の間隔で再び行う
            if result != "done" or remaining >= free:
                return False
            free = remaining
        return self.read(_truncate_wal, fallback=False)

    def close(self) -> None:
        """使用できない状態にして、使用していない接続を全て閉じる。"""
        with self._guard:
            self._opened = False
            _close_connections(self._idle)

    def warn(self, error: Exception) -> None:
        """保存先の失敗を、理由が変わった場合に限りログに残す。"""
        detail = f"{type(error).__name__}: {error}"
        with self._guard:
            if detail == self._warned:
                return
            self._warned = detail
        logger.warning("解析結果を保存できない（path=%s detail=%s）", self.path, detail)

    def _write(
        self, run: Callable[[sqlite3.Connection, int], object], wait: WaitBudget
    ) -> WriteResult:
        """トランザクションを 1 つ実行する（`_writing` の中で呼ぶ）。"""
        generation = self.generation
        try:
            taken = self._take()
            if taken is None:
                return "failed"
            generation, connection = taken
            with self._returning(generation, connection):
                if not _begin(connection, wait):
                    return "timeout"
                run(connection, generation)
                connection.execute("COMMIT")
        except (OSError, sqlite3.Error, UnicodeEncodeError) as error:
            # 書き込みの途中の接続は、閉じる際に元に戻る
            self._fail(error, generation)
            return "failed"
        with self._guard:
            self._warned = None
        return "done"

    def _take(self) -> tuple[int, sqlite3.Connection] | None:
        """今の世代の接続を取り出す（無ければ開く。使用できない状態なら `None`）。"""
        with self._guard:
            if self.path is None or not self._opened:
                return None
            if self._idle:
                return self._idle.pop()
            return self.generation, _connect(self.path)

    @contextlib.contextmanager
    def _returning(self, generation: int, connection: sqlite3.Connection) -> Generator[None]:
        """接続の使用を終えたら `_idle` に戻し、失敗した接続・前の世代の接続・余りは閉じる。"""
        kept = False
        try:
            yield
            with self._guard:
                kept = (
                    self._opened
                    and generation == self.generation
                    and len(self._idle) < IDLE_CONNECTIONS
                )
                if kept:
                    self._idle.append((generation, connection))
        finally:
            if not kept:
                connection.close()

    def _fail(self, error: Exception, generation: int) -> None:
        """破損を表すエラーなら保存先を再作成し、それ以外は警告を残す。"""
        if _primary_code(error) not in _BROKEN_CODES or self.path is None:
            self.warn(error)
            return
        try:
            with self._guard:
                # ほかのスレッドが先に再作成していれば何もしない
                if self._opened and generation == self.generation:
                    self._opened = False
                    self._recreate(self.path, "broken", f"{type(error).__name__}: {error}")
                    self._opened = True
        except (OSError, sqlite3.Error) as failure:
            self.warn(failure)

    def _open(self, path: Path) -> None:
        """保存先を作成するか、形式を確認して必要なら再作成する（`_guard` の中で呼ぶ）。"""
        if not path.exists():
            _create(path)
            return
        expected = store_format()
        try:
            with contextlib.closing(_connect(path)) as connection:
                found = dict(connection.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.Error as error:
            # SQLite でない・`meta` が無い: 再作成する。ほかの失敗（ロック・権限など）は中身を消さない
            if _primary_code(error) not in (*_BROKEN_CODES, sqlite3.SQLITE_ERROR):
                raise
            self._recreate(path, "broken", f"{type(error).__name__}: {error}")
            return
        changed = [
            f"{name}: {found.get(name)} → {value}"
            for name, value in expected.items()
            if found.get(name) != value
        ]
        if changed:
            self._recreate(path, "version", "・".join(changed))

    def _recreate(self, path: Path, reason: Literal["version", "broken"], detail: str) -> None:
        """保存先と付属のファイルを削除して作成し直す（`_guard` の中で呼ぶ）。"""
        _close_connections(self._idle)
        self.generation += 1
        for target in self._paths():
            # フォルダなど、通常のファイルでないものは削除しない
            if target.is_file():
                target.unlink()
        _create(path)
        logger.log(
            logging.INFO if reason == "version" else logging.WARNING,
            "解析結果の保存先を再作成した（reason=%s detail=%s）",
            reason,
            detail,
        )

    def _paths(self) -> list[Path]:
        """保存先・`-wal`・`-shm` のパスを返却する。"""
        path = self.path
        if path is None:
            return []
        return [path, path.with_name(f"{path.name}-wal"), path.with_name(f"{path.name}-shm")]

    def _free_pages(self) -> int:
        """空き領域のページの数を返却する（読み取れなければ 0）。"""
        return self.read(lambda connection, _: _pragma(connection, "freelist_count"), 0)


def _close_connections(idle: list[tuple[int, sqlite3.Connection]]) -> None:
    """使用していない接続を全て閉じる。"""
    while idle:
        idle.pop()[1].close()


def _connect(path: Path) -> sqlite3.Connection:
    """ある保存先のファイルを開く（無いファイルは作らない）。"""
    connection = sqlite3.connect(
        f"{path.absolute().as_uri()}?mode=rw",
        uri=True,
        isolation_level=None,
        check_same_thread=False,
    )
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def _create(path: Path) -> None:
    """所有者のみが読み書きできるファイルを作成し、テーブルと形式の番号を保存する。"""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    with contextlib.closing(_connect(path)) as connection:
        # `auto_vacuum` は、テーブルを作成する前に限り設定できる
        connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(f"BEGIN;{STORE_SCHEMA}")
        connection.executemany("INSERT INTO meta VALUES (?, ?)", store_format().items())
        connection.execute("COMMIT")


def _begin(connection: sqlite3.Connection, wait: WaitBudget) -> bool:
    """残り時間の中で書き込みのロックを取得し、取得できたかを返却する。"""
    started = time.monotonic()
    try:
        connection.execute(f"PRAGMA busy_timeout={math.ceil(wait.seconds * 1000)}")
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        if _primary_code(error) != sqlite3.SQLITE_BUSY:
            raise
        return False
    finally:
        wait.spend(time.monotonic() - started)
    return True


def _pragma(connection: sqlite3.Connection, name: str) -> int:
    """整数を返却する PRAGMA の値を読み取る。"""
    return cast("tuple[int]", connection.execute(f"PRAGMA {name}").fetchone())[0]


def _truncate_wal(connection: sqlite3.Connection, _generation: int) -> bool:
    """`-wal` を切り詰め、切り詰められたかを返却する。"""
    # 読み取りの終わりを待つ間は書き込みも止まるため、待たずに次の間隔で再び行う
    connection.execute("PRAGMA busy_timeout=0")
    return _pragma(connection, "wal_checkpoint(TRUNCATE)") == 0
