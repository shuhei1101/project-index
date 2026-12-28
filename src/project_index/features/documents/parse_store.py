"""解析結果の行の取得・保存・照合。"""

from __future__ import annotations

import threading
import time
import weakref
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

from project_index.features.documents.parse_database import WaitBudget
from project_index.features.documents.parse_rows import (
    TABLES,
    RowInsert,
    delete_rows,
    insert_row,
    is_saved,
    load_entries,
    load_payload,
    load_problems,
    load_text,
    oldest_rows,
    select_unmatched,
    select_versions,
    to_insert,
    touch_rows,
    unsaved_parts,
)
from project_index.features.documents.parsed import (
    ParsedBody,
    ParsedDocument,
    ParsedFile,
    RowRef,
    Table,
    key_digest,
)
from project_index.features.documents.types import LoadProblem
from project_index.shared.json_types import YamlObject
from project_index.shared.timeouts import current_timeouts

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from project_index.features.documents.parse_database import ParseDatabase, WriteResult
    from project_index.features.documents.parsed import ParsedDocumentKey, ParsedFileKey

# 1 つの SQL に並べる鍵の数
SELECT_CHUNK = 500
# 1 つのトランザクションで保存する件数
SAVE_BATCH = 100
# 1 つのトランザクションで削除する行の数の上限
DELETE_BATCH = 500


@dataclass(frozen=True, slots=True)
class StoredFile:
    """保存先の行から復元した、文書の値を解決する前のファイルの解析結果。"""

    row: RowRef
    # （要素の番号, 文書の値のハッシュ）
    entries: tuple[tuple[int | None, str], ...]
    problems: tuple[LoadProblem, ...]


@dataclass(frozen=True, slots=True)
class StoredDocument:
    """保存先の行から復元した、自身の本文を解決する前の文書の値。"""

    row: RowRef
    data: YamlObject
    metadata: YamlObject
    body_path: str | None
    own_body_sha: str | None
    # 本文の SHA → バージョン
    versions: dict[str, str]


def _no_rows() -> dict[Table, set[RowRef]]:
    """テーブルごとの空の行の集合を作る。"""
    return {table: set() for table in TABLES}


class ParseStore:
    """解析結果を鍵の並びでまとめて取得・保存し、保存した文字列で照合する。"""

    def __init__(self, database: ParseDatabase) -> None:
        self.database = database
        # 残り時間の中で保存できなかったファイルと本文（キャッシュから破棄されたものは保存しない）
        self._pending: list[weakref.ref[ParsedFile] | weakref.ref[ParsedBody]] = []
        # 前回の更新の後に取得した行
        self._used: dict[Table, set[RowRef]] = _no_rows()
        # 前回の容量の確認の後に保存したか、前回の削除か返却を途中で終えたか
        self._changed = False
        # 復元に失敗した行。次の保存で削除する
        self._broken: dict[Table, set[RowRef]] = _no_rows()
        # `_pending`・`_used`・`_changed`・`_broken` の読み書きを守る
        self._lock = threading.Lock()

    def find_files(self, keys: Sequence[ParsedFileKey]) -> dict[ParsedFileKey, StoredFile]:
        """鍵の並びのうち、保存した解析結果があるものを返却する。"""
        by_digest = {key_digest(key): key for key in keys}
        found: dict[ParsedFileKey, StoredFile] = {}
        for row, (digest, entries, problems) in self._select(
            "parsed_files", "key", ("entries", "problems"), list(by_digest)
        ):
            key = by_digest[digest]
            stored = self._restore(
                "parsed_files",
                row,
                lambda row=row, key=key, entries=entries, problems=problems: StoredFile(
                    row=row,
                    entries=load_entries(entries),
                    problems=load_problems(key.path, problems),
                ),
            )
            if stored is not None:
                found[key] = stored
        return found

    def find_documents(
        self, keys: Sequence[ParsedDocumentKey]
    ) -> dict[ParsedDocumentKey, StoredDocument]:
        """鍵の並びのうち、保存した文書の値があるものを返却する。"""
        by_digest = {key_digest(key): key for key in keys}
        rows = self._select("parsed_documents", "key", ("payload",), list(by_digest))
        refs = [row for row, _ in rows]
        versions = self.database.read(
            lambda connection, generation: select_versions(connection, refs, generation), {}
        )
        found: dict[ParsedDocumentKey, StoredDocument] = {}
        for row, (digest, payload) in rows:
            stored = self._restore(
                "parsed_documents",
                row,
                lambda row=row, payload=payload: StoredDocument(
                    row, *load_payload(payload), versions=versions.get(row, {})
                ),
            )
            if stored is not None:
                found[by_digest[digest]] = stored
        return found

    def find_bodies(self, shas: Sequence[str]) -> dict[str, ParsedBody]:
        """SHA の並びのうち、保存した本文があるものを返却する。"""
        found: dict[str, ParsedBody] = {}
        # UTF-8 として壊れた 1 行で取得全体を失敗させないよう、バイト列で取得する
        for row, (sha, text) in self._select(
            "parsed_bodies",
            "content_sha",
            ("CAST(text AS BLOB)",),
            [bytes.fromhex(sha) for sha in dict.fromkeys(shas)],
        ):
            body = self._restore(
                "parsed_bodies",
                row,
                lambda row=row, sha=sha, text=text: ParsedBody(sha.hex(), load_text(text), row),
            )
            if body is not None:
                found[body.sha] = body
        return found

    def save(
        self,
        files: Sequence[ParsedFile],
        bodies: Sequence[ParsedBody],
        wait: WaitBudget,
        *,
        defer: bool = False,
    ) -> WriteResult:
        """ファイルの解析結果と、それが指す文書の値・本文・バージョンのうち、保存していないものを保存する。"""
        generation = self.database.generation
        # 指す先が無いファイルの行を残さないよう、本文 → 文書の値 → ファイルの順に並べる
        parts = unsaved_parts(files, bodies, generation)
        unsaved_files = [file for file in files if not is_saved(file, generation)]
        for batch in (
            *batched(parts, SAVE_BATCH, strict=False),
            *batched(unsaved_files, SAVE_BATCH, strict=False),
        ):
            result = self._save_batch([to_insert(item) for item in batch], wait)
            if result == "done":
                continue
            if result == "timeout" and defer:
                self._defer(files, bodies)
            return result
        return "done"

    def save_pending(self) -> None:
        """残り時間の中で保存できなかった解析結果を保存する。"""
        with self._lock:
            pending, self._pending = self._pending, []
        alive = [item for item in (ref() for ref in pending) if item is not None]
        files = [item for item in alive if isinstance(item, ParsedFile)]
        bodies = [item for item in alive if isinstance(item, ParsedBody)]
        self.save(files, bodies, WaitBudget(current_timeouts().parse_store_upkeep_sec), defer=True)

    def unmatched_documents(self, rows: Sequence[RowRef], word: str) -> set[RowRef]:
        """照合用の文字列に単語を含まないと確認した文書の行を返却する。"""
        return self.database.read(
            lambda connection, generation: select_unmatched(
                connection, "parsed_documents", rows, word, generation
            ),
            set[RowRef](),
        )

    def unmatched_bodies(self, rows: Sequence[RowRef], word: str) -> set[RowRef]:
        """照合用の文字列に単語を含まないと確認した本文の行を返却する。"""
        return self.database.read(
            lambda connection, generation: select_unmatched(
                connection, "parsed_bodies", rows, word, generation
            ),
            set[RowRef](),
        )

    def schema_results(self) -> dict[str, str | None]:
        """保存したスキーマの検査結果を全て返却する（スキーマの内容のハッシュ → 違反の説明）。"""
        rows: list[tuple[bytes, str | None]] = self.database.read(
            lambda connection, _: connection.execute(
                "SELECT schema_hash, violation FROM schema_checks"
            ).fetchall(),
            [],
        )
        return {digest.hex(): violation for digest, violation in rows}

    def save_schema_results(self, results: Mapping[str, str | None]) -> WriteResult:
        """スキーマの検査結果を保存する（同じハッシュの行は最終使用日時のみを更新する）。"""
        now = int(time.time())
        rows = [(bytes.fromhex(digest), violation, now) for digest, violation in results.items()]

        def run(connection: sqlite3.Connection, _generation: int) -> None:
            connection.executemany(
                "INSERT INTO schema_checks(schema_hash, violation, last_used_at) VALUES (?, ?, ?)"
                " ON CONFLICT(schema_hash) DO UPDATE SET last_used_at = excluded.last_used_at",
                rows,
            )

        result = self.database.write(run, WaitBudget(current_timeouts().parse_store_upkeep_sec))
        if result == "done":
            self._mark_changed()
        return result

    def touch(self, before: int, *, rows: Mapping[Table, Collection[RowRef]] | None = None) -> None:
        """使用した行のうち、最終使用日時が `before` より前の行を今の日時にする。"""
        with self._lock:
            used, self._used = self._used, _no_rows()
        for table in TABLES:
            targets = used[table] | set((rows or {}).get(table, ()))
            for chunk in batched(targets, SELECT_CHUNK, strict=False):
                if self._touch_rows(table, chunk, before) != "done":
                    # 更新できなかった行は、次の間隔で再び更新する
                    self._use(table, chunk)

    def delete_oldest(self, limit: int) -> int:
        """最終使用日時が早い行から上限以下になるまで削除し、空き領域を返却する。"""
        deleted = 0
        finished = True
        while (used := self.database.used_bytes()) > limit:
            generation, rows = self._oldest(used - limit)
            if not rows:
                break
            finished = self._delete(generation, rows) == "done"
            if not finished:
                break
            deleted += len(rows)
        # 使用量が上限以下でも、空き領域がファイルの大きさを上限より大きくしている場合がある
        if not self.database.shrink() or not finished:
            self._mark_changed()
        return deleted

    def take_changed(self) -> bool:
        """容量の確認が要るかを返却し、記録を戻す。"""
        with self._lock:
            changed, self._changed = self._changed, False
            return changed

    def _select(
        self, table: Table, unique: str, columns: tuple[str, ...], digests: Sequence[bytes]
    ) -> list[tuple[RowRef, tuple[bytes, ...]]]:
        """一意の列の値の並びから、行と（一意の列, ほかの列）の値を取得する。"""
        found: list[tuple[RowRef, tuple[bytes, ...]]] = []
        for chunk in batched(digests, SELECT_CHUNK, strict=False):
            sql = (
                f"SELECT id, {', '.join((unique, *columns))} FROM {table}"  # noqa: S608
                f" WHERE {unique} IN ({', '.join('?' * len(chunk))})"
            )

            def run(
                connection: sqlite3.Connection,
                generation: int,
                sql: str = sql,
                chunk: tuple[bytes, ...] = chunk,
            ) -> list[tuple[RowRef, tuple[bytes, ...]]]:
                rows: list[tuple[int, *tuple[bytes, ...]]] = connection.execute(
                    sql, chunk
                ).fetchall()
                return [(RowRef(generation, row_id), tuple(values)) for row_id, *values in rows]

            found.extend(self.database.read(run, []))
        return found

    def _restore[T](self, table: Table, row: RowRef, restore: Callable[[], T]) -> T | None:
        """取得した 1 行を値にし、復元できなければ、その行のみを保存されていないものにする。"""
        try:
            value = restore()
        except Exception as error:  # noqa: BLE001 - pickle の復元が送出する例外は種類が決まらない
            with self._lock:
                self._broken[table].add(row)
            self.database.warn(error)
            return None
        self._use(table, (row,))
        return value

    def _use(self, table: Table, rows: Iterable[RowRef]) -> None:
        """使用した行を記録する。"""
        with self._lock:
            self._used[table].update(rows)

    def _mark_changed(self) -> None:
        """次の間隔で容量を確認するように記録する。"""
        with self._lock:
            self._changed = True

    def _save_batch(self, inserts: Sequence[RowInsert], wait: WaitBudget) -> WriteResult:
        """1 つのトランザクションで保存し、保存した行を解析結果に記録する。"""
        with self._lock:
            broken: list[tuple[Table, set[RowRef]]] = [
                (table, set(rows)) for table, rows in self._broken.items() if rows
            ]
        saved: list[RowRef] = []

        def run(connection: sqlite3.Connection, generation: int) -> None:
            # 復元できない行を先に削除し、同じ鍵の行を保存できるようにする
            for table, rows in broken:
                delete_rows(connection, table, rows, generation)
            now = int(time.time())
            saved.extend(RowRef(generation, insert_row(connection, item, now)) for item in inserts)

        result = self.database.write(run, wait)
        if result != "done":
            return result
        with self._lock:
            self._changed = True
            for table, rows in broken:
                self._broken[table] -= rows
        for insert, row in zip(inserts, saved, strict=True):
            item = insert.item
            # 前の世代に保存したバージョンは、今の世代には無い
            if isinstance(item, ParsedDocument):
                item.saved_versions = {sha for sha, _ in insert.versions}
            item.row = row
        return "done"

    def _defer(self, files: Sequence[ParsedFile], bodies: Sequence[ParsedBody]) -> None:
        """保存できなかったファイルと本文を、後から保存するものに加える。"""
        generation = self.database.generation
        rest = [
            file
            for file in files
            if not is_saved(file, generation) or unsaved_parts([file], [], generation)
        ]
        with self._lock:
            self._pending.extend(weakref.ref(file) for file in rest)
            self._pending.extend(
                weakref.ref(body) for body in bodies if not is_saved(body, generation)
            )

    def _touch_rows(self, table: Table, rows: Sequence[RowRef], before: int) -> WriteResult:
        """1 つのトランザクションで最終使用日時を更新する。"""
        return self.database.write(
            lambda connection, generation: touch_rows(connection, table, rows, before, generation),
            WaitBudget(current_timeouts().parse_store_upkeep_sec),
        )

    def _oldest(self, excess: int) -> tuple[int, list[tuple[Table, int]]]:
        """最終使用日時が早い順に、大きさの和が `excess` に達するまでの行を、世代と一緒に返却する。"""
        generation, candidates = self.database.read(
            lambda connection, generation: (generation, oldest_rows(connection, DELETE_BATCH)),
            (-1, []),
        )
        rows: list[tuple[Table, int]] = []
        total = 0
        for table, row_id, size in candidates:
            if total >= excess:
                break
            rows.append((table, row_id))
            total += size
        return generation, rows

    def _delete(self, expected: int, rows: Sequence[tuple[Table, int]]) -> WriteResult:
        """1 つのトランザクションで行を削除する（世代が変わっていれば削除しない）。"""

        def run(connection: sqlite3.Connection, generation: int) -> None:
            for table in TABLES:
                targets = [RowRef(expected, row_id) for name, row_id in rows if name == table]
                delete_rows(connection, table, targets, generation)

        return self.database.write(run, WaitBudget(current_timeouts().parse_store_upkeep_sec))
