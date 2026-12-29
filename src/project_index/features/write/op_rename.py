"""`rename` の操作の適用。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.pages import not_found_error
from project_index.features.write.types import (
    WriteResultItem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from project_index.features.seen.types import LastRead
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import RenameOp
    from project_index.features.write.session import WriteSession

from project_index.features.write.document_check import check_and_commit
from project_index.features.write.rename_plan import plan_rename, renamed_content
from project_index.features.write.rename_referrers import rewrite_referrers
from project_index.features.write.session import check_version, document_diff, writable_table


def apply_rename(
    session: WriteSession,
    checker: DocumentChecker,
    operation: RenameOp,
    index: int,
    last_reads: Mapping[str, LastRead],
    now: datetime,
) -> list[tuple[WriteResultItem, DocumentTable]]:
    """`rename` 1 件を当てて、改名した文書と参照元を検査し、通れば記録する。"""
    if operation.id is None or operation.expected_version is None:
        msg = "rename に id か expected_version がありません"
        raise RuntimeError(msg)
    existing = session.docs.get(operation.id)
    if existing is None:
        raise not_found_error(session.source_id, [operation.id], list(session.docs))
    table = writable_table(session.target.source.table(existing.kind), "id")
    check_version(existing, operation.expected_version, last_read=last_reads.get(existing.id))
    plan = plan_rename(session, operation, table, existing)
    text = renamed_content(session, table, existing, plan, now)
    body: dict[str, str | None] = {}
    if table.body_file is not None and plan.moved is not None:
        body = {plan.moved[1]: existing.body, plan.moved[0]: None}
    if table.records is None and plan.file_path != existing.path:
        session.commit(existing.path, None, table)
    renamed, unchecked = check_and_commit(
        session,
        checker,
        table,
        plan.file_path,
        text,
        index=existing.record_index,
        doc_id=plan.new_id,
        new=False,
        previous=existing.data,
        bodies=body,  # pyright: ignore[reportArgumentType]
    )
    item = WriteResultItem(
        index=index,
        id=renamed.id,
        status="renamed",
        version=renamed.version,
        diff=document_diff(existing, renamed, {}),
        unchecked=unchecked,
        path=renamed.body_path or renamed.path,
        renamed_from=existing.id,
    )
    return [(item, table), *rewrite_referrers(session, checker, plan, index, now)]
