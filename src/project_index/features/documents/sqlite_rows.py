"""SQLite の表の行を読み取り専用で読んで文書にし、ファイルが変わったときだけ読み直す。"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast

from project_index.features.documents.cache_ledger import CacheUnit
from project_index.features.documents.fields import resolve_metadata
from project_index.features.documents.types import Document
from project_index.shared.errors import Violation
from project_index.shared.files import file_stamp
from project_index.shared.hashing import content_hash, typed_hash, value_hash
from project_index.shared.yaml_plain import dump_plain

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.sources.types import DocumentTable, SqliteTable
    from project_index.shared.json_types import YamlObject, YamlValue

__all__ = [
    "RowState",
    "SqliteRowCache",
    "SqliteRows",
    "SqliteSignature",
    "file_signature",
    "inspect_table",
    "read_rows",
]


@dataclass(frozen=True)
class SqliteSignature:
    """読み直すかを決めるファイルと WAL のファイルの更新日時とサイズ。"""

    db: tuple[int, int]
    wal: tuple[int, int] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RowState:
    """次の読み込みで文書を再利用するかの判定に使用する、1 行の値のハッシュと警告。"""

    value_hash: str
    # JSON として読み込めない列の警告（文書を再利用した読み込みでも返却する）
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class SqliteRows:
    """1 つの行から作った文書と、配信しなかった行の数と警告。"""

    documents: list[Document] = field(default_factory=list[Document])
    omitted: int = 0
    warnings: list[str] = field(default_factory=list[str])
    signature: SqliteSignature | None = None
    # 文書の ID → 次の読み込みで再利用するための行の状態
    states: dict[str, RowState] = field(default_factory=dict[str, RowState])


def file_signature(path: Path) -> SqliteSignature | None:
    """SQLite のファイルと `-wal` のファイルの更新日時とサイズを返す。"""
    db = file_stamp(path)
    if db is None:
        return None
    return SqliteSignature(db=db, wal=file_stamp(path.with_name(path.name + "-wal")))


def _quote(identifier: str) -> str:
    """SQL の識別子として引用する。"""
    return '"' + identifier.replace('"', '""') + '"'


def _sqlite_of(table: DocumentTable) -> SqliteTable:
    """`sqlite` を持つ行の `sqlite` を返す。"""
    if table.sqlite is None:
        message = f"SQLite の表を指さない行です: {table.id}"
        raise ValueError(message)
    return table.sqlite


def _resolve_file(source_root: Path, sqlite: SqliteTable) -> Path | None:
    """`sqlite.file` を配信元のフォルダで解き、配下でなければ `None` を返す。"""
    root = source_root.resolve()
    path = (root / sqlite.file).resolve()
    return path if path.is_relative_to(root) else None


def _connect(path: Path) -> sqlite3.Connection:
    """ファイルを作らず書き込まない接続を開く。"""
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def _select(sqlite: SqliteTable, id_column: str) -> tuple[str, str]:
    """行を読む `SELECT` と、`where` に該当する行を数える `SELECT COUNT(*)` を作る。"""
    columns = ", ".join(_quote(column.name) for column in sqlite.columns)
    where = "" if sqlite.where is None else f" WHERE {sqlite.where}"
    order_by = sqlite.order_by or f"{_quote(id_column)} ASC"
    # where・order_by は配信元の設定に利用者が書いた SQL の断片で、読み取り専用の接続で 1 文だけ実行する
    source = f"{_quote(sqlite.table)}{where}"
    rows = f"SELECT {columns} FROM {source} ORDER BY {order_by} LIMIT {sqlite.limit + 1}"  # noqa: S608
    count = f"SELECT COUNT(*) FROM {source}"  # noqa: S608
    return rows, count


def _decode(
    values: tuple[object, ...], sqlite: SqliteTable, row_id: str, warnings: list[str]
) -> YamlObject:
    """行の値を `columns[]` の並びの辞書にし、`json` の列を配列・オブジェクトにする。"""
    data: YamlObject = {}
    for column, value in zip(sqlite.columns, values, strict=True):
        # json の列: 文字列を JSON として読み、読めない値は空にして警告する
        if column.type == "json" and isinstance(value, str):
            try:
                data[column.name] = json.loads(value)
            except json.JSONDecodeError:
                data[column.name] = None
                warnings.append(f"{row_id}: 列 {column.name} の値を JSON として読めません")
            continue
        # SQLite が返す列の値を、そのまま文書の値にする
        data[column.name] = cast("YamlValue", value)
    return data


def _document(data: YamlObject, index: int, source_id: str, table: DocumentTable) -> Document:
    """行の辞書から 1 件の文書を作る（本文は列の YAML、バージョンは本文のハッシュ）。"""
    sqlite = _sqlite_of(table)
    # 空の配列の列（`aliases: []` など）は、共通のキーを持たない文書と同じに扱う
    metadata = {key: value for key, value in resolve_metadata(data, table).items() if value != []}
    document_id = str(data[table.column("id")])
    metadata["id"] = document_id
    if not metadata.get("name"):
        metadata["name"] = document_id
    body = dump_plain(data)
    return Document(
        id=document_id,
        kind=table.id,
        source_id=source_id,
        path=sqlite.file,
        record_index=index,
        data=data,
        body=body,
        body_path=None,
        metadata=metadata,
        version=content_hash(body),
        created=None,
        updated=None,
    )


def _fetch(
    conn: sqlite3.Connection, sqlite: SqliteTable, id_column: str
) -> tuple[list[tuple[object, ...]], int]:
    """上限までの行と、上限を超えて配信しなかった行の数を読む。"""
    rows_sql, count_sql = _select(sqlite, id_column)
    rows: list[tuple[object, ...]] = conn.execute(rows_sql).fetchall()
    # 上限を超えた: where に該当する行を数えて、配信しない行の数にする
    if len(rows) > sqlite.limit:
        total = int(conn.execute(count_sql).fetchone()[0])
        return rows[: sqlite.limit], total - sqlite.limit
    return rows, 0


def _kept_signature(
    before: SqliteSignature | None, after: SqliteSignature | None
) -> SqliteSignature | None:
    """読む前と閉じた後の署名から、読んだ行と一緒に持つ署名を選ぶ。

    WAL のモードのファイルは読み取り専用の接続でも空の `-wal` を作るので、違いがそれだけなら閉じた後の署名を持つ。
    それ以外の違い（読んでいる間の書き込み）は読む前の署名を持ち、次の呼び出しで読み直させる。
    """
    created_empty_wal = (
        before is not None
        and after is not None
        and before.db == after.db
        and before.wal is None
        and after.wal is not None
        and after.wal[1] == 0
    )
    return after if created_empty_wal else before


def _unchanged_document(
    previous: Document | None, before: RowState | None, row_hash: str, index: int
) -> Document | None:
    """列の値が前回と同じなら前回の文書を、違えば `None` を返す。"""
    if previous is None or before is None or before.value_hash != row_hash:
        return None
    # 途中の行の増減や並びの変更で番号が変わった: 番号のみを差し替える
    return previous if previous.record_index == index else replace(previous, record_index=index)


def read_rows(
    source_root: Path, source_id: str, table: DocumentTable, previous: SqliteRows | None = None
) -> SqliteRows:
    """SQLite のファイルを読み取り専用で開き、表かビューの行を 1 行 1 件の文書にする。"""
    sqlite = _sqlite_of(table)
    path = _resolve_file(source_root, sqlite)
    if path is None:
        return SqliteRows(warnings=[f"配信元の外のファイルを指しています: {sqlite.file}"])
    signature = file_signature(path)
    id_column = table.column("id")
    # id に対応する列が columns[] に無い: 文書の ID を決められないので行を読まない
    if id_column not in {column.name for column in sqlite.columns}:
        return SqliteRows(
            warnings=[f"id に対応する列 {id_column} が columns[] にありません"],
            signature=signature,
        )
    try:
        conn = _connect(path)
    except sqlite3.Error as error:
        return SqliteRows(warnings=[f"{sqlite.file} を開けません（{error}）"])
    try:
        fetched, omitted = _fetch(conn, sqlite, id_column)
    except sqlite3.Error as error:
        return SqliteRows(warnings=[f"{sqlite.file} の表 {sqlite.table} を読めません（{error}）"])
    finally:
        conn.close()
    signature = _kept_signature(signature, file_signature(path))
    names = [column.name for column in sqlite.columns]
    warnings: list[str] = []
    documents: list[Document] = []
    states: dict[str, RowState] = {}
    before = previous or SqliteRows()
    reusable = {document.id: document for document in before.documents}
    for index, values in enumerate(fetched):
        row_id = str(dict(zip(names, values, strict=True)).get(id_column))
        # 重なる ID: 最初の行だけを残す
        if row_id in states:
            warnings.append(f"ID が重なる行があります: {row_id}（最初の行だけを配信します）")
            continue
        state = before.states.get(row_id)
        row_hash = typed_hash(values)
        document = _unchanged_document(reusable.get(row_id), state, row_hash, index)
        # 新しい行か、列の値が変わった行: 文書を作る
        if document is None or state is None:
            row_warnings: list[str] = []
            data = _decode(values, sqlite, row_id, row_warnings)
            document = _document(data, index, source_id, table)
            state = RowState(value_hash=row_hash, warnings=tuple(row_warnings))
        states[row_id] = state
        warnings.extend(state.warnings)
        documents.append(document)
    return SqliteRows(
        documents=documents, omitted=omitted, warnings=warnings, signature=signature, states=states
    )


def _definition_hash(table: DocumentTable) -> str:
    """行の id・`sqlite`・`metadata`・`alias_type` から行の定義のハッシュを求める。"""
    sqlite = _sqlite_of(table)
    return value_hash(
        {
            "id": table.id,
            "sqlite": sqlite.model_dump(),
            "metadata": table.metadata,
            "alias_type": table.alias_type,
        }
    )


class SqliteRowCache:
    """配信元と行の定義ごとに読んだ行を持ち、署名か行の定義が変わったときだけ読み直す。"""

    def __init__(self, ledger: CacheLedger) -> None:
        self.ledger = ledger
        # （配信元の ID、行の id と行の定義のハッシュ）→ 保持している単位と読んだ結果
        self._entries: dict[tuple[str, str], tuple[CacheUnit, SqliteRows]] = {}
        self._lock = threading.Lock()

    def rows(self, source_root: Path, source_id: str, table: DocumentTable) -> SqliteRows:
        """署名が前回と同じなら読んだ行を、違えば読み直した行を返す。"""
        path = _resolve_file(source_root, _sqlite_of(table))
        signature = None if path is None else file_signature(path)
        unit = CacheUnit(
            kind="sqlite",
            source=source_id,
            root=source_root,
            key=f"{table.id}:{_definition_hash(table)}",
        )
        key = (source_id, unit.key)
        with self._lock:
            cached = self._entries.get(key)
            # 前回と同じ署名: 読んだ行を使い回す
            if cached is not None and signature is not None and cached[1].signature == signature:
                self.ledger.use(cached[0])
                return cached[1]
            # 値が変わっていない行は、前の結果の文書を再利用する
            previous = None if cached is None else cached[1]
            result = read_rows(source_root, source_id, table, previous)
            result = replace(result, documents=self.ledger.hold(unit, result.documents))
            self._drop(key)
            self._entries[key] = (unit, result)
            return result

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの行の読んだ結果を捨て、合計から減ったバイト数を返却する。"""
        with self._lock:
            return self._drop((unit.source, unit.key))

    def _drop(self, key: tuple[str, str]) -> int:
        """1 つのキーの結果を捨て、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        entry = self._entries.pop(key, None)
        return 0 if entry is None else self.ledger.release(entry[0], entry[1].documents)


def _table_violations(
    conn: sqlite3.Connection, table: DocumentTable, index: int
) -> list[Violation]:
    """表かビューと、`columns[]`・`metadata` が指す列の有無を確かめる。"""
    sqlite = _sqlite_of(table)
    prefix = f"documents[{index}]"
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (sqlite.table,),
    ).fetchone()
    # 表もビューも無い
    if found is None:
        return [
            Violation(
                path=f"{prefix}.sqlite.table",
                rule=f"表かビューがありません: {sqlite.table}",
            )
        ]
    actual = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({_quote(sqlite.table)})")}
    listed = {column.name for column in sqlite.columns}
    violations = [
        Violation(
            path=f"{prefix}.sqlite.columns[{position}].name",
            rule=f"表に列がありません: {column.name}",
        )
        for position, column in enumerate(sqlite.columns)
        if column.name not in actual
    ]
    # metadata が指す列: 表にも columns[] にも要る
    violations.extend(
        Violation(
            path=f"{prefix}.metadata.{key}",
            rule=f"列がありません: {column}",
            fix="表の列を columns[] に記載してください",
        )
        for key, column in table.metadata.items()
        if column not in actual or column not in listed
    )
    # id に対応する列（metadata に id が無ければ列 id）: 文書の ID にするので columns[] に要る
    id_column = table.column("id")
    if "id" not in table.metadata and (id_column not in actual or id_column not in listed):
        violations.append(
            Violation(
                path=f"{prefix}.sqlite.columns",
                rule=f"id に対応する列がありません: {id_column}",
                fix="文書の ID にする列を columns[] に記載するか、metadata.id で列を指してください",
            )
        )
    return violations


def inspect_table(
    source_root: Path, table: DocumentTable, index: int
) -> tuple[list[Violation], list[Violation]]:
    """`sqlite` を持つ行のファイル・表かビュー・列の有無を確認し、違反と警告を返す。"""
    sqlite = _sqlite_of(table)
    prefix = f"documents[{index}]"
    path = _resolve_file(source_root, sqlite)
    # ファイルが無い・配信元の外を指す
    if path is None or not path.is_file():
        rule = f"ファイルがありません: {sqlite.file}"
        return [Violation(path=f"{prefix}.sqlite.file", rule=rule)], []
    try:
        conn = _connect(path)
        try:
            violations = _table_violations(conn, table, index)
        finally:
            conn.close()
    except sqlite3.Error as error:
        rule = f"ファイルを開けません: {sqlite.file}（{error}）"
        return [Violation(path=f"{prefix}.sqlite.file", rule=rule)], []
    if violations:
        return violations, []
    rows = read_rows(source_root, "", table)
    warnings: list[Violation] = []
    # 上限を超えた行: 配信しない行の数を警告にする
    if rows.omitted:
        warnings.append(
            Violation(
                path=f"{prefix}.sqlite.limit",
                rule=f"limit（{sqlite.limit}）を超えた {rows.omitted} 行を配信していません",
            )
        )
    warnings.extend(Violation(path=f"{prefix}.sqlite", rule=warning) for warning in rows.warnings)
    return [], warnings
