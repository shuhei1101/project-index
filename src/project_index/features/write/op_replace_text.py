"""`replace_text` の操作の適用。"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from project_index.features.search.fields import known_fields
from project_index.features.search.filter_check import check_filter
from project_index.features.search.filters import match_filter
from project_index.features.search.types import SearchRequest
from project_index.features.write.replace import replace_in_body, replace_in_values
from project_index.features.write.text_edits import (
    BODY_KEY,
)
from project_index.features.write.types import (
    WriteResultItem,
)
from project_index.shared.errors import (
    ValidationFailedError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.documents.types import Document
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.markdown import UncheckedKey
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession

from project_index.features.write.body import markdown_body
from project_index.features.write.document_check import check_and_commit
from project_index.features.write.operations import ReplaceTextOp, invalid_argument
from project_index.features.write.session import (
    content_for,
    document_diff,
    finish_write,
    skip_columns,
    stamp_dates,
    writes_dates,
)


def _columns(paths: list[str] | None, table: DocumentTable) -> list[str] | None:
    """項目のパスの先頭の共通のキーを、種類の行の列名へ読み替える。"""
    if paths is None:
        return None
    result: list[str] = []
    for path in paths:
        head, dot, rest = path.partition(".")
        column = table.column(head)
        result.append(f"{column}{dot}{rest}")
    return result


def _matched(
    session: WriteSession, checker: DocumentChecker, operation: ReplaceTextOp
) -> list[str]:
    """`filter` に該当する、書き込みを許す種類の文書の ID を返す。"""
    source = session.target.source
    schemas = [
        checker.store.row_schema(session.target, table.id)
        for table in source.config.documents
        if table.enabled
    ]
    fields = known_fields(schemas)
    violations = check_filter(SearchRequest(filter=operation.filter), fields)
    if violations:
        raise invalid_argument(violations)
    today = datetime.now(UTC).astimezone().date()
    return [
        document.id
        for document in session.docs.values()
        if source.table(document.kind).is_writable
        and match_filter(operation.filter, document, fields=fields, today=today)
    ]


def _replaced_body(
    session: WriteSession, document: Document, old: str, new: str, seen: set[str]
) -> tuple[dict[str, str], int]:
    """本文のファイルの `old` を `new` にした本文と件数を返す（置換が無ければ空と 0）。"""
    path = markdown_body(document, seen)
    current = None if path is None else session.read_body(path)
    if path is None or current is None:
        return {}, 0
    body, found = replace_in_body(current, old=old, new=new)
    return ({path: body} if found else {}), found


def _commit_replaced(
    session: WriteSession,
    checker: DocumentChecker,
    table: DocumentTable,
    document: Document,
    text: str,
    bodies: Mapping[str, str],
) -> tuple[Document, list[UncheckedKey]]:
    """置換した文書を検査して記録する。違反には項目のパスの前に文書の ID を付ける。"""
    try:
        return check_and_commit(
            session,
            checker,
            table,
            document.path,
            text,
            index=document.record_index,
            doc_id=None,
            new=False,
            previous=document.data,
            bodies=bodies,
        )
    except ValidationFailedError as error:
        raise ValidationFailedError(
            message=error.message,
            violations=[
                dataclasses.replace(violation, path=f"{document.id}#{violation.path}")
                for violation in error.violations
            ],
        ) from error


def apply_replace_text(
    session: WriteSession,
    checker: DocumentChecker,
    operation: ReplaceTextOp,
    index: int,
    now: datetime,
) -> list[tuple[WriteResultItem, DocumentTable]]:
    """`replace_text` 1 件を、`filter` に該当する文書ごとに当てて検査し、全て通れば記録する。"""
    if operation.old is None or operation.new is None:
        msg = "replace_text に old か new がありません"
        raise RuntimeError(msg)
    done: list[tuple[WriteResultItem, DocumentTable]] = []
    fields = operation.fields
    value_fields = None if fields is None else [path for path in fields if path != BODY_KEY]
    with_body = fields is None or BODY_KEY in fields
    seen: set[str] = set()
    for doc_id in _matched(session, checker, operation):
        session.check_deadline()
        document = session.docs[doc_id]
        table = session.target.source.table(document.kind)
        text = session.text(document.path)
        current, container = content_for(table, text, document, document.path)
        count = replace_in_values(
            current,
            old=operation.old,
            new=operation.new,
            fields=_columns(value_fields, table),
            skip=skip_columns(table),
        )
        bodies, found = (
            _replaced_body(session, document, operation.old, operation.new, seen)
            if with_body
            else ({}, 0)
        )
        count += found
        if count == 0:
            continue
        if writes_dates(session, table):
            stamp_dates(current, "update", now, None)
        new_text = finish_write(table, current, container, document, text)
        new_document, unchecked = _commit_replaced(
            session, checker, table, document, new_text, bodies
        )
        done.append(
            (
                WriteResultItem(
                    index=index,
                    id=new_document.id,
                    status="updated",
                    version=new_document.version,
                    diff=document_diff(document, new_document, bodies),
                    unchecked=unchecked,
                    count=count,
                ),
                table,
            )
        )
    return done
