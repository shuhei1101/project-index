"""`update`・`replace` の操作の適用。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.documents.pages import not_found_error
from project_index.features.write.apply import apply_operation
from project_index.features.write.array_keys import expand_array_keys
from project_index.features.write.columns import (
    to_columns,
    to_given_keys,
)
from project_index.features.write.text_edits import apply_body
from project_index.features.write.types import (
    SkippedOperation,
    WriteResultItem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from project_index.features.documents.types import Document
    from project_index.features.seen.types import LastRead
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import ReplaceOp, UpdateOp
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping

from project_index.features.write.body import check_body, create_body
from project_index.features.write.document_check import check_and_commit
from project_index.features.write.session import (
    check_version,
    content_for,
    document_diff,
    finish_write,
    stamp_dates,
    writable_table,
    writes_dates,
)


def _update_content(
    session: WriteSession,
    operation: UpdateOp | ReplaceOp,
    document: Document,
    table: DocumentTable,
    now: datetime,
    schema: YamlMapping,
    *,
    skipped: list[SkippedOperation] | None = None,
) -> tuple[str, str]:
    """`update`・`replace` を当てた、(ファイルのパス, 新しい内容) を返す。"""
    text = session.text(document.path)
    current, container = content_for(table, text, document, document.path)
    new_content = apply_operation(current, operation, schema=schema, skipped=skipped)
    if operation.op == "replace":
        new_content = CommentedMap(new_content)
    if writes_dates(session, table):
        stamp_dates(new_content, operation.op, now, current)
    return document.path, finish_write(table, new_content, container, document, text)


def apply_update(
    session: WriteSession,
    checker: DocumentChecker,
    operation: UpdateOp | ReplaceOp,
    index: int,
    last_reads: Mapping[str, LastRead],
    now: datetime,
) -> tuple[WriteResultItem, DocumentTable]:
    """`update`・`replace` 1 件を当てて検査し、通れば記録する。"""
    if operation.id is None:
        msg = "操作に id がありません"
        raise RuntimeError(msg)
    existing = session.docs.get(operation.id)
    if existing is None:
        raise not_found_error(session.source_id, [operation.id], list(session.docs))
    table = writable_table(session.target.source.table(existing.kind), "id")
    current = existing.data if operation.op == "update" else None
    given = operation
    # 何もしなかった操作: 書き戻しの分は指定したキー、操作を当てる分は列名で集まる
    expand_skips: list[SkippedOperation] = []
    apply_skips: list[SkippedOperation] = []
    operation = expand_array_keys(operation, table, current, index=index, skipped=expand_skips)
    operation = to_columns(operation, table, index=index)
    if operation.expected_version is None:
        msg = "操作に expected_version がありません"
        raise RuntimeError(msg)
    check_version(existing, operation.expected_version, last_read=last_reads.get(existing.id))
    check_body(operation, table, existing)
    # 本文のファイルを持つ文書は本文を当て、持たない要素は列の値と本文があれば本文のファイルを作る
    if existing.body_path is not None:
        new_body = apply_body(existing.body, operation, index=index)
        body = {} if new_body is None else {existing.body_path: new_body}
    else:
        body = create_body(session, operation, table, existing.path, index)
    schema = checker.store.row_schema(session.target, existing.kind)
    path, text = _update_content(
        session, operation, existing, table, now, schema, skipped=apply_skips
    )
    new_document, unchecked = check_and_commit(
        session,
        checker,
        table,
        path,
        text,
        index=existing.record_index,
        doc_id=None,
        new=False,
        previous=existing.data,
        bodies=body,
    )
    return (
        WriteResultItem(
            index=index,
            id=new_document.id,
            status="updated" if operation.op == "update" else "replaced",
            version=new_document.version,
            diff=document_diff(existing, new_document, body),
            unchecked=unchecked,
            skipped=[*expand_skips, *to_given_keys(apply_skips, given, table)],
        ),
        table,
    )
