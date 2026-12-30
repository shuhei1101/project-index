"""保存先の行の値の作成・復元と、行の追加・取得・更新・削除の SQL。"""

import json
import pickle
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, get_args

from project_index.features.documents.parsed import (
    ParsedBody,
    ParsedDocument,
    ParsedFile,
    RowRef,
    Table,
    key_digest,
)
from project_index.features.documents.types import LoadProblem, LoadReason
from project_index.shared.match_text import joined_match_text, normalize_text

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable, Sequence

    from project_index.shared.json_types import YamlObject

TABLES: tuple[Table, ...] = get_args(Table)
# テーブルごとの、文字列とバイト列の列の大きさの和
_SIZES: dict[Table, str] = {
    "parsed_files": "octet_length(entries) + octet_length(problems)",
    "parsed_documents": "octet_length(payload) + octet_length(match_text)",
    "parsed_bodies": "coalesce(octet_length(text) + octet_length(match_text), 0)",
    "schema_checks": "octet_length(schema_hash) + coalesce(octet_length(violation), 0)",
}

# （要素の番号, 文書の値のハッシュ）の並び
type FileEntries = tuple[tuple[int | None, str], ...]
# 理由の種類・説明・行・列
type _ProblemRow = tuple[LoadReason, str, int | None, int | None]
# 内容・メタデータ・本文のファイルのパス・自身の本文の SHA
type DocumentPayload = tuple[YamlObject, YamlObject, str | None, str | None]


@dataclass(frozen=True, slots=True)
class RowInsert:
    """保存する 1 件と、書き込みの前に作った行の値。"""

    item: ParsedBody | ParsedDocument | ParsedFile
    table: Table
    # 列の名前（先頭は一意の列）と値
    columns: tuple[str, ...]
    values: tuple[object, ...]
    # 文書のバージョン: （本文の SHA, バージョン）
    versions: tuple[tuple[str, str], ...] = ()


def load_entries(data: bytes) -> FileEntries:
    """保存した文書の並びを値に戻す。"""
    return cast("FileEntries", _unpickle(data))


def load_problems(path: str, data: bytes) -> tuple[LoadProblem, ...]:
    """保存した、文書にできなかった理由を値に戻す（パスは鍵が持つため保存しない）。"""
    return tuple(LoadProblem(path, *item) for item in cast("list[_ProblemRow]", _unpickle(data)))


def load_payload(data: bytes) -> DocumentPayload:
    """保存した文書の値を戻す。"""
    return cast("DocumentPayload", _unpickle(data))


def load_text(data: bytes | None) -> str | None:
    """保存した本文のバイト列を文字列にする（UTF-8 として読めなかった本文は `None`）。"""
    return None if data is None else data.decode("utf-8")


def _unpickle(data: bytes) -> object:
    """サーバーが保存したバイト列を値に戻す。"""
    # 読み込むのは、所有者のみが読み書きできる状態のフォルダのファイルに限る
    return cast("object", pickle.loads(data))  # noqa: S301


def _row_ids(rows: Iterable[RowRef], generation: int) -> str:
    """世代が同じ行の番号を、`json_each` に指定する配列にする。"""
    return json.dumps([row.id for row in rows if row.generation == generation])


def is_saved(item: ParsedBody | ParsedDocument | ParsedFile, generation: int) -> bool:
    """今の世代に保存したか。"""
    return item.row is not None and item.row.generation == generation


def unsaved_parts(
    files: Sequence[ParsedFile], bodies: Sequence[ParsedBody], generation: int
) -> list[ParsedBody | ParsedDocument]:
    """保存していない本文と、保存していない文書の値（保存していないバージョンを持つものを含む）を並べる。"""
    documents = [entry.document for file in files for entry in file.entries]
    own_bodies = [document.own_body for document in documents if document.own_body is not None]
    unsaved_bodies = [body for body in (*bodies, *own_bodies) if not is_saved(body, generation)]
    unsaved_documents = [
        document
        for document in documents
        if not is_saved(document, generation) or document.versions.keys() - document.saved_versions
    ]
    # 同じオブジェクトは 1 回のみ保存する（等値の比較をしない型のため、同じオブジェクトに限り重なる）
    return [*dict.fromkeys(unsaved_bodies), *dict.fromkeys(unsaved_documents)]


def to_insert(item: ParsedBody | ParsedDocument | ParsedFile) -> RowInsert:
    """保存する 1 件の行の値を作る。"""
    match item:
        case ParsedBody(sha=sha, text=text):
            match_text = None if text is None else normalize_text(text)
            values = (bytes.fromhex(sha), text, match_text)
            return RowInsert(item, "parsed_bodies", ("content_sha", "text", "match_text"), values)
        case ParsedDocument():
            own_sha = None if item.own_body is None else item.own_body.sha
            payload = pickle.dumps((item.data, item.metadata, item.body_path, own_sha))
            values = (key_digest(item.key), payload, joined_match_text(item.data))
            columns = ("key", "payload", "match_text")
            versions = tuple(item.versions.copy().items())
            return RowInsert(item, "parsed_documents", columns, values, versions)
        case ParsedFile():
            entries = tuple((e.index, e.document.key.element_hash) for e in item.entries)
            problems = tuple((p.reason, p.detail, p.line, p.column) for p in item.problems)
            values = (key_digest(item.key), pickle.dumps(entries), pickle.dumps(problems))
            return RowInsert(item, "parsed_files", ("key", "entries", "problems"), values)


def insert_row(connection: sqlite3.Connection, insert: RowInsert, now: int) -> int:
    """1 件を保存して行の番号を返却する（同じ鍵の行があれば、値を変えずにその番号）。"""
    unique = insert.columns[0]
    # 文字列のまま指定すると、共有する本文の文字列が UTF-8 の複製を持ち続けるため、バイト列で指定する
    marks = ["CAST(? AS TEXT)" if isinstance(value, str) else "?" for value in insert.values]
    values = [v.encode("utf-8") if isinstance(v, str) else v for v in insert.values]
    row = cast(
        "tuple[int] | None",
        connection.execute(
            f"INSERT INTO {insert.table}({', '.join(insert.columns)}, last_used_at)"  # noqa: S608
            f" VALUES ({', '.join(marks)}, ?) ON CONFLICT({unique}) DO NOTHING RETURNING id",
            (*values, now),
        ).fetchone(),
    )
    if row is None:
        row = cast(
            "tuple[int]",
            connection.execute(
                f"SELECT id FROM {insert.table} WHERE {unique} = ?",  # noqa: S608
                insert.values[:1],
            ).fetchone(),
        )
    connection.executemany(
        "INSERT OR IGNORE INTO document_versions VALUES (?, ?, ?)",
        [(row[0], bytes.fromhex(sha), version) for sha, version in insert.versions],
    )
    return row[0]


def delete_rows(
    connection: sqlite3.Connection, table: Table, rows: Iterable[RowRef], generation: int
) -> None:
    """世代が同じ行を削除する。"""
    connection.execute(
        f"DELETE FROM {table} WHERE id IN (SELECT value FROM json_each(?))",  # noqa: S608
        (_row_ids(rows, generation),),
    )


def touch_rows(
    connection: sqlite3.Connection,
    table: Table,
    rows: Iterable[RowRef],
    before: int,
    generation: int,
) -> None:
    """世代が同じ行のうち、最終使用日時が `before` より前の行を今の日時にする。"""
    connection.execute(
        f"UPDATE {table} SET last_used_at = ? WHERE last_used_at < ?"  # noqa: S608
        " AND id IN (SELECT value FROM json_each(?))",
        (int(time.time()), before, _row_ids(rows, generation)),
    )


def oldest_rows(connection: sqlite3.Connection, limit: int) -> list[tuple[Table, int, int]]:
    """全てのテーブルから、最終使用日時が早い順に（テーブル, 番号, 大きさ）を `limit` 件まで取得する。"""
    rows: list[tuple[int, Table, int, int]] = []
    for table in TABLES:
        found: list[tuple[int, int, int]] = connection.execute(
            f"SELECT last_used_at, id, {_SIZES[table]} FROM {table}"  # noqa: S608
            " ORDER BY last_used_at LIMIT ?",
            (limit,),
        ).fetchall()
        rows.extend((used_at, table, row_id, size) for used_at, row_id, size in found)
    return [(table, row_id, size) for _, table, row_id, size in sorted(rows)[:limit]]


def select_versions(
    connection: sqlite3.Connection, rows: Iterable[RowRef], generation: int
) -> dict[RowRef, dict[str, str]]:
    """文書の行ごとの、本文の SHA → バージョンを取得する。"""
    selected: list[tuple[int, bytes, str]] = connection.execute(
        "SELECT document_id, body_sha, version FROM document_versions"
        " WHERE document_id IN (SELECT value FROM json_each(?))",
        (_row_ids(rows, generation),),
    ).fetchall()
    found: dict[RowRef, dict[str, str]] = {}
    for document_id, sha, version in selected:
        found.setdefault(RowRef(generation, document_id), {})[sha.hex()] = version
    return found


def select_unmatched(
    connection: sqlite3.Connection,
    table: Table,
    rows: Iterable[RowRef],
    word: str,
    generation: int,
) -> set[RowRef]:
    """世代が同じ行のうち、照合用の文字列に単語を含まない行を取得する。"""
    # 保存先の行は、メモリの文書より先に削除される場合がある。含む行を取得すると、削除された行の文書を候補から失うため、
    # 含まないと確認した行を取得し、呼び出し元が候補から除外する
    selected: list[tuple[int]] = connection.execute(
        f"SELECT id FROM {table} WHERE id IN (SELECT value FROM json_each(?))"  # noqa: S608
        " AND instr(match_text, ?) = 0",
        (_row_ids(rows, generation), word),
    ).fetchall()
    return {RowRef(generation, row[0]) for row in selected}
