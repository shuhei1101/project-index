"""PoC: 解析の結果を、内容・パス・行の定義をキーにして SQLite に 1 つだけ保存する。"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pickle
import sqlite3
import subprocess
import threading
import unicodedata
import weakref
from typing import TYPE_CHECKING

from project_index.features.documents.loader import documents_from_text
from project_index.features.documents.types import LoadProblem

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from project_index.features.documents.types import Document
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable

# 保存の形式の番号（解析の結果の型・解析の処理を変えたら増やす）
FORMAT = b"3"
SELECT_CHUNK = 500
# `*` の値の間の区切り（正規化した語に含まれない文字）
LEAF_SEPARATOR = "\0"
# これより少ない件数は、git を呼ばずに内容を読んで SHA を求める
GIT_MIN_FILES = 8


class Parsed:
    """1 つのファイルの解析の結果（日時を付ける前）。同じキーの結果はワークツリーの間で共有する。"""

    __slots__ = ("__weakref__", "body_paths", "documents", "problems")

    def __init__(
        self,
        documents: list[Document],
        problems: list[LoadProblem],
        body_paths: Sequence[str] = (),
    ) -> None:
        self.documents = documents
        self.problems = problems
        # 指す本文のファイル（無いものを含む）。変化の照合に使う
        self.body_paths = body_paths


def blob_sha(data: bytes) -> str:
    """Git の blob と同じ SHA-1 を求める。"""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def normalize(text: str) -> str:
    """検索の照合と同じ、NFKC と `casefold` をした文字列にする。"""
    return unicodedata.normalize("NFKC", text).casefold()


def leaves(value: object) -> list[str]:
    """入れ子の値から文字列の葉を集める（検索の `*` の値と同じ）。"""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaves(item)]
    return []


def _salted(source_id: str) -> str:
    """計測で、指定した配信元だけを保存した結果が無い状態にする（`POC_SALT={配信元}:{値}`）。"""
    salt = os.environ.get("POC_SALT", "")
    return source_id + salt if salt.startswith(f"{source_id}:") else source_id


def _digest(*parts: bytes) -> bytes:
    """長さを付けてつないだ値のハッシュを求める。"""
    hashed = hashlib.blake2b(digest_size=20)
    for part in parts:
        hashed.update(b"%d:" % len(part) + part)
    return hashed.digest()


def clean_shas(root: Path) -> dict[str, str]:
    """内容が索引と同じ追跡済みの通常のファイルの SHA を、`root` からのパスで返す（Git の管理外は空）。"""
    base = ["git", "--no-optional-locks", "-C", str(root)]
    listed = subprocess.run([*base, "ls-files", "-s", "-v", "-z"], capture_output=True, check=False)
    # Git の管理外
    if listed.returncode:
        return {}
    changed = subprocess.run(
        [*base, "diff-files", "--name-only", "--relative", "-z"], capture_output=True, check=True
    )
    shas: dict[str, str] = {}
    for line in os.fsdecode(listed.stdout).split("\0"):
        # `H 100644 {SHA} 0\t{パス}`。H 以外（assume-unchanged・skip-worktree）と通常のファイル以外は使わない
        if line.startswith(("H 100644 ", "H 100755 ")):
            shas[line[52:]] = line[9:49]
    for path in os.fsdecode(changed.stdout).split("\0"):
        shas.pop(path, None)
    return shas


def _decode(data: bytes) -> str:
    """`Path.read_text` と同じ改行の変換をして文字列にする。"""
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


class ParseStore:
    """解析の結果の SQLite と、同じキーの結果をプロセスの中で共有する弱参照。"""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._local = threading.local()
        self._write = threading.Lock()
        self._live: weakref.WeakValueDictionary[bytes, Parsed] = weakref.WeakValueDictionary()
        self.stats = {"live": 0, "stored": 0, "parsed": 0}
        self._connect().executescript(
            "CREATE TABLE IF NOT EXISTS parsed(key BLOB PRIMARY KEY, payload BLOB);"
            "CREATE TABLE IF NOT EXISTS bodies(key BLOB PRIMARY KEY, paths BLOB);"
            "CREATE TABLE IF NOT EXISTS texts(id INTEGER PRIMARY KEY, body TEXT, leaves TEXT);"
        )

    def _connect(self) -> sqlite3.Connection:
        """スレッドごとの接続を返す。"""
        connection: sqlite3.Connection | None = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            self._local.connection = connection
        return connection

    def _select(self, table: str, column: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """キーの並びの値をまとめて引く。"""
        found: dict[bytes, bytes] = {}
        connection = self._connect()
        for start in range(0, len(keys), SELECT_CHUNK):
            chunk = keys[start : start + SELECT_CHUNK]
            marks = ",".join("?" * len(chunk))
            sql = f"SELECT key, {column} FROM {table} WHERE key IN ({marks})"  # noqa: S608
            found.update(connection.execute(sql, chunk))
        return found

    def contains(self, ids: Iterable[int], column: str, wanted: str) -> set[int]:
        """正規化済みの文字列に、正規化した語を含む文書の番号を返す（GIL の外で照合する）。"""
        rows = self._connect().execute(
            f"SELECT id FROM texts WHERE id IN (SELECT value FROM json_each(?)) AND ({column})",  # noqa: S608
            (json.dumps(list(ids)), *([wanted] * column.count("?"))),
        )
        return {row[0] for row in rows}

    def load_worktree(
        self, root: Path, wanted: Sequence[tuple[DocumentTable, str, str]], source_id: str
    ) -> list[Parsed]:
        """作業ツリーのファイルの解析の結果を返す。"""
        shas = clean_shas(root) if len(wanted) >= GIT_MIN_FILES else {}
        resolved_root = root.resolve()

        def read(path: str) -> bytes | OSError:
            try:
                with open(f"{root}/{path}", "rb") as file:
                    return file.read()
            except OSError as error:
                return error

        def read_body(path: str) -> bytes | OSError:
            target = root / path
            # 配信元の外を指す・通常のファイルでない: 無いものとする
            if not target.resolve().is_relative_to(resolved_root) or not target.is_file():
                return FileNotFoundError(path)
            return read(path)

        def sha_of(path: str) -> str:
            found = shas.get(path)
            if found is None:
                data = read_body(path)
                found = shas[path] = "" if isinstance(data, OSError) else blob_sha(data)
            return found

        return self.load(root, wanted, source_id, sha_of=sha_of, read=read, read_body=read_body)

    def load(
        self,
        root: Path,
        wanted: Sequence[tuple[DocumentTable, str, str]],
        source_id: str,
        *,
        sha_of: Callable[[str], str],
        read: Callable[[str], bytes | OSError],
        read_body: Callable[[str], bytes | OSError],
    ) -> list[Parsed]:
        """(行, 行の定義のハッシュ, パス) の並びの解析の結果を、保存したものか解析で求めて返す。"""

        source = _salted(source_id).encode()
        first = [
            _digest(FORMAT, source, hashed.encode(), path.encode(), sha_of(path).encode())
            for _, hashed, path in wanted
        ]
        # 本文のファイルを指す行: 本文のファイルの並びを引き、その内容の SHA もキーに含める
        with_body = [k for k, (table, _, _) in zip(first, wanted, strict=True) if table.body_file]
        bodies = self._select("bodies", "paths", with_body) if with_body else {}
        keys: list[bytes | None] = []
        for key, (table, _, _) in zip(first, wanted, strict=True):
            if table.body_file is None:
                keys.append(key)
            elif key in bodies:
                paths: list[str] = pickle.loads(bodies[key])  # noqa: S301
                keys.append(_digest(key, *(f"{p}\0{sha_of(p)}".encode() for p in paths)))
            else:
                keys.append(None)
        result = [None if key is None else self._live.get(key) for key in keys]
        missing = [key for key, item in zip(keys, result, strict=True) if item is None and key]
        stored = self._select("parsed", "payload", missing) if missing else {}
        rows: list[tuple[bytes, Parsed]] = []
        body_rows: list[tuple[bytes, bytes]] = []
        loaded: list[Parsed] = []
        for (table, hashed, path), key, live in zip(wanted, keys, result, strict=True):
            # 同じキーの結果を保持している: 共有する
            if live is not None:
                self.stats["live"] += 1
                loaded.append(live)
                continue
            # 保存した結果がある: 復元する
            if key is not None and key in stored:
                self.stats["stored"] += 1
                parsed = self._live.setdefault(key, Parsed(*pickle.loads(stored[key])))  # noqa: S301
                loaded.append(parsed)
                continue
            self.stats["parsed"] += 1
            parsed, new_key, body_row = _parse(
                root, path, table, hashed, source_id, read, read_body
            )
            loaded.append(parsed)
            if new_key is not None:
                self._live[new_key] = parsed
                rows.append((new_key, parsed))
                if body_row is not None:
                    body_rows.append(body_row)
        if rows:
            self._insert(rows, body_rows)
        return loaded

    def _insert(
        self, rows: list[tuple[bytes, Parsed]], body_rows: list[tuple[bytes, bytes]]
    ) -> None:
        """解析の結果と、照合に使う正規化済みの文字列を 1 つのトランザクションで保存する。"""
        texts = [
            (normalize(d.body), LEAF_SEPARATOR.join(normalize(leaf) for leaf in leaves(d.data)))
            for _, parsed in rows
            for d in parsed.documents
        ]
        with self._write:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            start = connection.execute("SELECT coalesce(max(id), 0) + 1 FROM texts").fetchone()[0]
            numbers = iter(range(start, start + len(texts)))
            payloads: list[tuple[bytes, bytes]] = []
            for key, parsed in rows:
                parsed.documents = [
                    dataclasses.replace(d, text_id=next(numbers)) for d in parsed.documents
                ]
                payloads.append((key, pickle.dumps((parsed.documents, parsed.problems, parsed.body_paths), 5)))
            connection.executemany(
                "INSERT INTO texts VALUES (?, ?, ?)",
                [(start + index, *text) for index, text in enumerate(texts)],
            )
            connection.executemany("INSERT OR REPLACE INTO parsed VALUES (?, ?)", payloads)
            connection.executemany("INSERT OR REPLACE INTO bodies VALUES (?, ?)", body_rows)
            connection.execute("COMMIT")


def _parse(
    root: Path,
    path: str,
    table: DocumentTable,
    hashed: str,
    source_id: str,
    read: Callable[[str], bytes | OSError],
    read_body: Callable[[str], bytes | OSError],
) -> tuple[Parsed, bytes | None, tuple[bytes, bytes] | None]:
    """ファイルを解析し、解析に使った内容そのものから求めたキーを添えて返す。"""
    data = read(path)
    # 読めない: 理由を今の処理と同じ文にし、保存しない
    if isinstance(data, OSError):
        return Parsed([], [LoadProblem(path=path, reason="unreadable", detail=str(data))]), None, None
    try:
        text = _decode(data)
    except UnicodeDecodeError as error:
        return Parsed([], [LoadProblem(path=path, reason="unreadable", detail=str(error))]), None, None
    bodies: dict[str, str] = {}

    def body_text(relative: str) -> str | None:
        content = read_body(relative)
        bodies[relative] = "" if isinstance(content, OSError) else blob_sha(content)
        if isinstance(content, OSError):
            return None
        try:
            return _decode(content)
        except UnicodeDecodeError:
            return None

    parsed = Parsed(
        *documents_from_text(text, root, path, table, source_id=source_id, read_body=body_text)
    )
    parsed.body_paths = list(bodies)
    sha = blob_sha(data).encode()
    key = _digest(FORMAT, _salted(source_id).encode(), hashed.encode(), path.encode(), sha)
    if table.body_file is None:
        return parsed, key, None
    full = _digest(key, *(f"{p}\0{body_sha}".encode() for p, body_sha in bodies.items()))
    return parsed, full, (key, pickle.dumps(list(bodies), 5))


def with_dates(document: Document, dates: Mapping[str, FileDates]) -> Document:
    """Git の日時があれば付けた文書を返す（無ければ内容の項目の日時のまま）。"""
    found = dates.get(document.body_path or document.path)
    if found is None or (document.created == found.created and document.updated == found.updated):
        return document
    return dataclasses.replace(document, created=found.created, updated=found.updated)
