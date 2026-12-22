"""書き込みの API の操作と設定ファイルの書き込みの適用と確認。"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.sources.types import (
    DocumentTable,
    ServedSource,
)
from project_index.features.write.types import DeleteRequest
from project_index.shared.commit_errors import DirectCommitNotPermittedError
from project_index.shared.errors import (
    InvalidArgumentError,
    ProjectIndexError,
    ValidationFailedError,
    Violation,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.commit_types import CommitDocumentsRequest
    from project_index.features.write.session import WriteSession

from project_index.features.write.commit_checks import (
    BodyChange,
    body_violations,
    deleted_documents,
    secret_violations,
    written_documents,
)
from project_index.features.write.commit_run import renamed_error
from project_index.features.write.delete_apply import DeletedDocuments, apply_deletes
from project_index.features.write.dispatch import AppliedOperations, apply_operations, atomic_error
from project_index.features.write.operations import check_operations, invalid_argument
from project_index.features.write.session import unique_tables

# 書き込みの API の `writes` と `deletes` の件数の合計の上限
WRITE_API_OPERATIONS_MAX = 1000


def check_commit_documents_size(request: CommitDocumentsRequest) -> None:
    """書き込みと削除の件数の合計と、書き込みの操作の必須のキーを確かめる。"""
    total = len(request.writes) + len(request.deletes)
    # 配信元の設定の書き換えだけの要求は、書き込みと削除が 0 件でもよい
    least = 0 if request.source_config is not None else 1
    if not least <= total <= WRITE_API_OPERATIONS_MAX:
        raise invalid_argument(
            [
                Violation(
                    path="writes",
                    rule=f"writes と deletes の合計を 1〜{WRITE_API_OPERATIONS_MAX} 件にしてください（今: {total} 件）",
                    fix="操作を分けて呼んでください",
                )
            ]
        )
    if request.writes:
        try:
            check_operations(request.writes, maximum=WRITE_API_OPERATIONS_MAX)
        except InvalidArgumentError as error:
            raise renamed_error(error, "writes") from error


def check_commit_documents_content(
    source: ServedSource,
    committable: frozenset[str],
    changed: list[tuple[str, int, str, str]],
    before: Mapping[str, Document],
    after: Mapping[str, Document],
    deleted: frozenset[str] = frozenset(),
) -> None:
    """書き換わる文書の種類・本文を断る種類の本文・秘密の値を確かめる（許可していない種類を先に判定する）。"""
    settings = source.config.direct_commit
    allowed: set[str] = set(settings.kinds) if settings is not None else set()
    violations: list[Violation] = []
    for name, index, doc_id, kind in changed:
        # 直コミットを許可していない種類
        if kind not in allowed:
            violations.append(
                Violation(
                    path=f"{name}[{index}]",
                    rule=f"{doc_id} の種類 {kind} は直コミットを許可していない種類です",
                    fix="作業 PR で書き込むか、配信元の設定の direct_commit.kinds を確認してください",
                    index=index,
                    doc=doc_id,
                )
            )
        # 書き込みの API の errors[] は文書の ID を持たないので、本文を断る違反は決まりの文に ID を入れる
        violations.extend(
            dataclasses.replace(
                violation,
                path=f"{name}[{index}].{violation.path}",
                rule=f"{doc_id} の{violation.rule}",
            )
            for violation in body_violations(
                index, doc_id, kind, BodyChange(before, after, deleted), settings
            )
        )
        violations.extend(
            dataclasses.replace(violation, path=f"{name}[{index}].{violation.path}")
            for violation in secret_violations(index, doc_id, before, after)
        )
    if violations:
        raise ValidationFailedError(
            message=f"直コミットできない変更があります: {len(violations)} 件",
            violations=violations,
            next_steps=["違反を修正してから再実行してください"],
        )
    # 許可する種類のうち、書き込みの API から直コミットできない種類
    blocked = sorted({kind for _, _, _, kind in changed if kind not in committable})
    if blocked:
        raise DirectCommitNotPermittedError(
            message=f"書き込みの API から {source.id} の {', '.join(blocked)} は直コミットできません",
            source_id=source.id,
            kinds=blocked,
            next_steps=["端末の設定の sources[].direct_commit.write_api_kinds を確認してください"],
        )


@dataclass
class CommittedDocuments:
    """書き込みの API の書き込みと削除を当てた結果。"""

    applied: AppliedOperations
    deleted: DeletedDocuments | None
    tables: list[DocumentTable]


def apply_commit_documents(
    session: WriteSession,
    checker: DocumentChecker,
    request: CommitDocumentsRequest,
    now: datetime,
) -> tuple[CommittedDocuments, list[tuple[str, int, str, str]], dict[str, Document]]:
    """書き込み・削除の順に当て、書き換わる文書と書き込む前の文書を返す。"""
    before = dict(session.docs)
    applied = apply_operations(session, checker, request.writes, {}, now)
    if applied.failures:
        raise renamed_error(atomic_error(applied.failures), "writes")
    written, previous = written_documents(applied, before)
    changed = [("writes", index, doc_id, kind) for index, doc_id, kind in written]
    tables = list(applied.tables)
    deleted: DeletedDocuments | None = None
    if request.deletes:
        delete_request = DeleteRequest(targets=request.deletes, on_referenced=request.on_referenced)
        try:
            deleted = apply_deletes(session, checker, delete_request)
        except ProjectIndexError as error:
            raise renamed_error(error, "deletes") from error
        changed += [
            ("deletes", index, doc_id, kind)
            for index, doc_id, kind in deleted_documents(delete_request, deleted, session)
        ]
        tables += [session.target.source.table(document.kind) for document in deleted.accepted]
    return (
        CommittedDocuments(applied, deleted, unique_tables(tables)),
        changed,
        {**before, **previous},
    )
