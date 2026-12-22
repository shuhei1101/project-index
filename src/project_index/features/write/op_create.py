"""`create` の操作の適用。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import set_field
from project_index.features.documents.fields import resolve_metadata
from project_index.features.write.apply import apply_operation
from project_index.features.write.array_keys import expand_array_keys
from project_index.features.write.columns import to_columns
from project_index.features.write.ids import generate_id
from project_index.features.write.placement import (
    new_document_path,
    new_record_path,
    normalized_new_path,
    requested_document_path,
)
from project_index.features.write.types import (
    WriteResultItem,
)
from project_index.shared.errors import (
    Violation,
)
from project_index.shared.yaml_io import (
    dump_roundtrip,
    load_roundtrip,
)

if TYPE_CHECKING:
    from datetime import datetime

    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping

from project_index.features.write.body import check_body, create_body
from project_index.features.write.document_check import check_and_commit
from project_index.features.write.operations import CreateOp, invalid_argument
from project_index.features.write.session import (
    document_diff,
    records_of,
    stamp_dates,
    writable_table,
    writes_dates,
)


def _requested_path(session: WriteSession, table: DocumentTable, new_path: str) -> tuple[str, bool]:
    """`create` の `new_path` の (配置先, 配列への追加か) を返す。

    配列へ追加する配置先は無いファイル、追加しない配置先は既にあるファイルを new_path の違反にする。
    """
    path, append = requested_document_path(table, new_path)
    # 配列へ追加する: 要素を追加する管理用の YAML が無ければ追加できない
    if append:
        if not session.exists(path):
            raise invalid_argument(
                [
                    Violation(
                        path="new_path",
                        rule=f"new_path（{path}）がありません",
                        fix="既にある管理用の YAML を指定してください",
                    )
                ]
            )
        return path, True
    # 1 ファイル 1 文書: 既にあるファイルは上書きしない
    if session.exists(path):
        raise invalid_argument(
            [
                Violation(
                    path="new_path",
                    rule=f"new_path（{path}）は既にあります",
                    fix="別のパスを指定してください",
                )
            ]
        )
    return path, False


def _placement(
    session: WriteSession, operation: CreateOp, table: DocumentTable, column_id: str | None
) -> tuple[str, bool]:
    """`create` の (配置先, 配列への追加か) を決める。"""
    # 指定したパスに作る
    if operation.new_path is not None:
        return _requested_path(session, table, operation.new_path)
    # records の種類: `paths` の先頭の管理用の YAML へ追加する（配置先は ID に依存しない）
    if table.records is not None:
        return new_record_path(table), True
    # 1 ファイル 1 文書: `paths` の先頭と ID から決める
    if column_id is None:
        msg = "ID も new_path も無い文書の配置先は決められません"
        raise RuntimeError(msg)
    return new_document_path(table, column_id), False


def _create_content(
    session: WriteSession,
    operation: CreateOp,
    table: DocumentTable,
    column_id: str | None,
    now: datetime,
) -> tuple[str, str, bool]:
    """`create` を当てた、(ファイルのパス, 新しい内容, 配列への追加か) を返す。

    `column_id` は ID の列に入れる値で、ID の列を持たない種類の文書では `None`。
    """
    path, append = _placement(session, operation, table, column_id)
    data = apply_operation(None, operation)
    # ID の列を持つ文書だけ ID を入れる（持たない文書は、読み込みがパスか要素の番号から ID を決める）
    if column_id is not None:
        set_field(data, table.column("id"), column_id)
    if writes_dates(session, table):
        stamp_dates(data, "create", now, None)
    if append:
        text = session.text(path) if session.exists(path) else ""
        file_map = load_roundtrip(text, file=path) if text else CommentedMap()
        if table.records is None:
            msg = "文書の行に records がありません"
            raise RuntimeError(msg)
        if get_field(file_map, table.records) is None:
            set_field(file_map, table.records, [])
        records_of(file_map, table.records).append(data)
        # 既にある管理用の YAML へ追加するときは、元のファイルの配列の字下げに合わせる
        return path, dump_roundtrip(file_map, original=text or None), True
    if session.exists(path):
        raise invalid_argument(
            [Violation(path="id", rule=f"{path} は既にあります", fix="別の ID にしてください")]
        )
    return path, dump_roundtrip(CommentedMap(data)), False


# スキーマを合成するキーワード（最上位にあると、ID の列を最上位の properties の外から取り込みうる）
_COMPOSING_KEYWORDS = ("allOf", "anyOf", "oneOf", "$ref")


def _lacks_id_column(session: WriteSession, checker: DocumentChecker, table: DocumentTable) -> bool:
    """種類の 1 文書のスキーマが ID の列を持たないか（最上位の properties に ID の列が無い）。"""
    # スキーマを持たない種類は ids.format で作る
    if table.schema_path is None:
        return False
    schema = checker.store.row_schema(session.target, table.id)
    # 最上位でスキーマを合成する: ID の列を取り込みうるため、ID の列を持つものとして扱う
    if any(key in schema for key in _COMPOSING_KEYWORDS):
        return False
    properties: object = schema.get("properties")
    # properties を持たない: 項目を定めていないため、ID の列を持つものとして扱う
    if not isinstance(properties, Mapping):
        return False
    return table.column("id") not in properties


def _new_id(
    session: WriteSession,
    operation: CreateOp,
    table: DocumentTable,
    columns: YamlMapping,
    created_ids: set[str],
    path_id: str | None = None,
) -> str:
    """作る文書の ID を決める（指定が無ければ `path_id`、それも無ければ `ids.format` で作る）。"""
    source = session.target.source
    doc_id = operation.id or columns.get("id") or path_id
    if doc_id is None:
        if source.config.ids_format is None:
            raise invalid_argument(
                [
                    Violation(
                        path="id",
                        rule="id が要ります（ids.format が無いため作れません）",
                        fix="id を指定するか、project-index.yaml に ids.format を設定してください",
                    )
                ]
            )
        doc_id = generate_id(
            source.config.ids_format,
            kind=table.id,
            data=columns,
            existing={*session.docs, *created_ids},
        )
    doc_id = str(doc_id)
    if doc_id in session.docs or doc_id in created_ids:
        raise invalid_argument(
            [Violation(path="id", rule=f"{doc_id} は既にあります", fix="別の ID にしてください")]
        )
    return doc_id


def _decide_id(
    session: WriteSession,
    checker: DocumentChecker,
    operation: CreateOp,
    table: DocumentTable,
    columns: YamlMapping,
    created_ids: set[str],
) -> tuple[str | None, str | None]:
    """作る文書の (ID, ID の列に入れる値) を決める。"""
    without_id = operation.id is None and columns.get("id") is None
    # ID の値が無く、ID の列を持たない種類: ID の列に値を入れない
    if without_id and _lacks_id_column(session, checker, table):
        # records の要素: 読み込みと同じく、追加した後の要素の番号か本文のファイルのパスが ID になる
        if table.records is not None:
            return None, None
        # 1 ファイル 1 文書で new_path を指定した: 正規化した new_path を ID にする
        if operation.new_path is not None:
            path_id = normalized_new_path(operation.new_path)
            return _new_id(session, operation, table, columns, created_ids, path_id), None
    doc_id = _new_id(session, operation, table, columns, created_ids)
    return doc_id, doc_id


def apply_create(
    session: WriteSession,
    checker: DocumentChecker,
    operation: CreateOp,
    index: int,
    created_ids: set[str],
    now: datetime,
) -> tuple[WriteResultItem, DocumentTable]:
    """`create` 1 件を当てて検査し、通れば記録する。"""
    if operation.kind is None:
        msg = "create に kind がありません"
        raise RuntimeError(msg)
    table = writable_table(session.target.source.table(operation.kind), "kind")
    operation = expand_array_keys(operation, table, None, index=index)
    operation = to_columns(operation, table, index=index)
    check_body(operation, table, None)
    columns = resolve_metadata(operation.data or {}, table)
    doc_id, column_id = _decide_id(session, checker, operation, table, columns, created_ids)
    path, text, appended = _create_content(session, operation, table, column_id, now)
    body = create_body(session, operation, table, path, index)
    # 配列へ追加した文書は、配列の末尾の要素
    index_in_file = (
        len(records_of(load_roundtrip(text), table.records or "")) - 1 if appended else None
    )
    document, unchecked = check_and_commit(
        session,
        checker,
        table,
        path,
        text,
        index=index_in_file,
        doc_id=doc_id,
        new=True,
        previous=None,
        bodies=body,
    )
    created_ids.add(document.id)
    return (
        WriteResultItem(
            index=index,
            id=document.id,
            status="created",
            version=document.version,
            diff=document_diff(None, document, body),
            unchecked=unchecked,
        ),
        table,
    )
