"""削除の対象の確認と参照の除外、文書の削除。"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from project_index.features.documents.field_paths import (
    field_arrays,
    get_field,
)
from project_index.features.documents.pages import not_found_error
from project_index.features.documents.parse_build import (
    resolve_body_path,
)
from project_index.features.documents.types import Document
from project_index.features.validation.parallel_checks import check_scripts
from project_index.features.write.types import (
    DeleteRequest,
    DeleteTarget,
    WriteResultItem,
)
from project_index.shared.errors import (
    DeleteNotAllowedError,
    DocumentReferencedError,
    ProjectIndexError,
    ValidationFailedError,
    Violation,
)
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import (
    dump_roundtrip,
    load_roundtrip,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping

from project_index.features.write.record_appends import records_of
from project_index.features.write.session import (
    check_version,
    content_for,
    finish_write,
    new_document,
    prefixed_violations,
)


def _points_to(row: object, ids: set[str]) -> bool:
    """関連の行が、`source` を持たずに `ids` のどれかを `to` で指すか。"""
    if not is_dict(row):
        return False
    to = row.get("to")
    return isinstance(to, str) and to in ids and "source" not in row


def _referrers(session: WriteSession, doc_id: str, leaving: set[str]) -> list[Document]:
    """残る文書のうち、`related` の `to` が消す文書の ID で `source` の無い行を持つ文書を返す。"""
    found: list[Document] = []
    for document in session.docs.values():
        if document.id in leaving:
            continue
        rows: object = document.metadata.get("related")
        if is_list(rows) and any(_points_to(row, {doc_id}) for row in rows):
            found.append(document)
    return found


def _unlink(session: WriteSession, referrer: Document, removed: set[str]) -> tuple[str, str]:
    """参照元の `related` の列から、消す文書を指す行を除いた、(パス, 新しい内容) を返す。"""
    table = session.target.source.table(referrer.kind)
    column = table.column("related")
    text = session.text(referrer.path)
    current, container = content_for(table, text, referrer, referrer.path)
    arrays = field_arrays(current, column)
    if not arrays:
        msg = "related の列が配列ではありません"
        raise RuntimeError(msg)
    # `**.` の列名では、最上位と入れ子の全ての配列から除く
    for rows in arrays:
        rows[:] = [row for row in rows if not _points_to(row, removed)]
    return referrer.path, finish_write(table, current, container, referrer, text)


def remove_documents(session: WriteSession, documents: list[Document]) -> None:
    """ファイル 1 つの文書はファイルを消し、`records` の文書は配列から要素を除く。"""
    source = session.target.source
    records = sorted(
        (document for document in documents if document.record_index is not None),
        key=lambda document: (document.path, -(document.record_index or 0)),
    )
    for document in documents:
        if document.record_index is None:
            session.check_deadline()
            session.commit(document.path, None, source.table(document.kind))
    for document in records:
        session.check_deadline()
        table = source.table(document.kind)
        if table.records is None:
            msg = "文書の行に records がありません"
            raise RuntimeError(msg)
        text = session.text(document.path)
        file_map = load_roundtrip(text, file=document.path)
        del records_of(file_map, table.records)[document.record_index or 0]
        session.commit(document.path, dump_roundtrip(file_map, original=text), table)
    _remove_bodies(session, [document for document in records if document.body_path is not None])


def _remove_bodies(session: WriteSession, documents: list[Document]) -> None:
    """消した要素の本文のファイルを、同じ管理用の YAML の残る要素が指していなければ消す。"""
    source = session.target.source
    for document in documents:
        session.check_deadline()
        table = source.table(document.kind)
        if table.records is None or table.body_file is None or document.body_path is None:
            continue
        file_map = load_roundtrip(session.text(document.path), file=document.path)
        remaining = {
            resolve_body_path(document.path, get_field(cast("YamlMapping", row), table.body_file))
            for row in records_of(file_map, table.records)
            if is_dict(row)
        }
        if document.body_path not in remaining and session.body_exists(document.body_path):
            session.bodies[document.body_path] = None


def _delete_target(
    session: WriteSession, item: DeleteTarget, leaving: set[str], on_referenced: str
) -> tuple[Document, list[Document]]:
    """消す文書と、参照を外す文書を返す（消せなければ例外を送る）。"""
    source = session.target.source
    document = session.docs.get(item.id)
    if document is None:
        raise not_found_error(session.source_id, [item.id], list(session.docs))
    table = source.table(document.kind)
    if not source.is_git and not table.is_writable:
        raise DeleteNotAllowedError(
            message=f"{table.id} は削除を許していません（documents[].writable）",
            kind=table.id,
        )
    check_version(document, item.expected_version, last_read=None)
    referrers = _referrers(session, item.id, leaving)
    if referrers and on_referenced == "fail":
        names = ", ".join(referrer.id for referrer in referrers)
        raise DocumentReferencedError(
            message=f"{item.id} は {names} から参照されています",
            doc_id=item.id,
            referrers=[referrer.id for referrer in referrers],
            next_steps=["on_referenced に unlink を指定すると、参照も除外して削除できます"],
        )
    # SQLite の表の行の文書は読み取り専用のため、参照を外す文書に含めない
    return document, [
        referrer for referrer in referrers if source.table(referrer.kind).sqlite is None
    ]


def _apply_unlinks(
    session: WriteSession, checker: DocumentChecker, unlink_plan: Mapping[str, set[str]]
) -> None:
    """参照元の `related` から消す文書を指す行を除き、検査に通れば記録する。"""
    target = session.target
    unlinked: list[Document] = []
    rules: list[Violation] = []
    for referrer_id, removed in unlink_plan.items():
        session.check_deadline()
        referrer = session.docs[referrer_id]
        table = target.source.table(referrer.kind)
        path, text = _unlink(session, referrer, removed)
        changed = new_document(session.build(path, text, table), referrer.record_index, referrer.id)
        unlinked.append(changed)
        rules = checker.check_rules(target, changed)
        # スクリプトを使用しない検査の違反: 残りの参照元へ進まない
        if rules:
            break
        session.commit(path, text, table)
    if not unlinked:
        return
    # `input: documents` の行は、文書ごとの検査に合格した後にまとめて実行する
    scripts = check_scripts(checker, target, unlinked, deadline=session.deadline)
    found = [*scripts[:-1], [*rules, *scripts[-1]]]
    # 参照元の順で、最初に違反のある 1 件のみを返却する
    first = next((violations for violations in found if violations), None)
    if first is not None:
        raise ValidationFailedError(
            message=f"検査に通らない操作があります: {len(first)} 件", violations=first
        )
    results = checker.check_batch(target, unlinked, on="write", deadline=session.deadline)
    violations = [violation for found in results for violation in found]
    if violations:
        raise ValidationFailedError(
            message=f"検査に通らない操作があります: {len(violations)} 件",
            violations=violations,
        )


@dataclass
class DeletedDocuments:
    """削除の対象を確かめて参照を外した結果。"""

    results: list[WriteResultItem]
    accepted: list[Document]
    # 参照を外した文書の ID → 外した後のバージョン
    unlinked: list[tuple[str, str]]
    # 参照を外す文書の ID → 外す原因になった消す文書の ID
    unlink_plan: dict[str, set[str]]


def apply_deletes(
    session: WriteSession, checker: DocumentChecker, request: DeleteRequest
) -> DeletedDocuments:
    """削除の対象を確かめ、参照を外す（`atomic` で失敗があれば送る）。"""
    leaving = {item.id for item in request.targets}
    results: list[WriteResultItem] = []
    failures: list[tuple[int, ProjectIndexError]] = []
    accepted: list[Document] = []
    unlink_plan: dict[str, set[str]] = {}
    for index, item in enumerate(request.targets):
        # 期限の超過は対象の失敗にせず、`atomic` によらず全体を止める
        session.check_deadline()
        try:
            document, referrers = _delete_target(session, item, leaving, request.on_referenced)
        except ProjectIndexError as error:
            failures.append((index, error))
            results.append(
                WriteResultItem(
                    index=index,
                    id=item.id,
                    status="failed",
                    errors=prefixed_violations(index, error),
                )
            )
            continue
        for referrer in referrers:
            unlink_plan.setdefault(referrer.id, set()).add(item.id)
        accepted.append(document)
        results.append(WriteResultItem(index=index, id=item.id, status="deleted"))
    if failures and request.atomic:
        raise failures[0][1]
    rejected = _check_delete_validators(session, checker, request, accepted, results)
    # 削除の時点の検査に合格しなかった文書は削除せず、その文書のために外す参照も外さない
    accepted = [document for document in accepted if document.id not in rejected]
    unlink_plan = {
        referrer_id: removed - rejected
        for referrer_id, removed in unlink_plan.items()
        if removed - rejected
    }
    _apply_unlinks(session, checker, unlink_plan)
    # 参照を外した文書と、外した後のバージョン
    unlinked = [(referrer_id, session.docs[referrer_id].version) for referrer_id in unlink_plan]
    return DeletedDocuments(
        results=results, accepted=accepted, unlinked=unlinked, unlink_plan=unlink_plan
    )


def _check_delete_validators(
    session: WriteSession,
    checker: DocumentChecker,
    request: DeleteRequest,
    accepted: list[Document],
    results: list[WriteResultItem],
) -> set[str]:
    """削除の時点の `validators[]` を通し、合格しなかった文書の `id` を返す（`atomic` なら送る）。"""
    index_of = {item.id: index for index, item in enumerate(request.targets)}
    rejected: set[str] = set()
    # 違反の出た文書を除いて残りを検査し直し、新規の違反が出なくなるまで繰り返す
    while True:
        remaining = [document for document in accepted if document.id not in rejected]
        found = [
            (index_of[document.id], error)
            for document, error in _delete_violations(session, checker, remaining)
        ]
        # 新規の違反が無い: 残りを削除する
        if not found:
            return rejected
        # 1 件でも違反がある `atomic: true`: 何も削除せずに送る
        if request.atomic:
            index, error = found[0]
            raise dataclasses.replace(error, violations=prefixed_violations(index, error))
        for index, error in found:
            rejected.add(request.targets[index].id)
            results[index] = WriteResultItem(
                index=index,
                id=request.targets[index].id,
                status="failed",
                errors=prefixed_violations(index, error),
            )


def _delete_violations(
    session: WriteSession, checker: DocumentChecker, remaining: list[Document]
) -> list[tuple[Document, ValidationFailedError]]:
    """残りの文書を全て削除する前提で、削除の時点の検査に通らない文書と違反を返す。"""
    delete_ids = [document.id for document in remaining]
    # `input: documents` の行は、残りの文書をまとめて 1 回だけ起動する
    batch = checker.check_batch(
        session.target, remaining, on="delete", delete_ids=delete_ids, deadline=session.deadline
    )
    found: list[tuple[Document, ValidationFailedError]] = []
    for document, batch_violations in zip(remaining, batch, strict=True):
        violations = [
            *checker.check_delete(
                session.target, document, delete_ids=delete_ids, deadline=session.deadline
            ),
            *batch_violations,
        ]
        if violations:
            error = ValidationFailedError(
                message=f"削除の時点の検査に通らない文書があります: {document.id}",
                violations=violations,
                next_steps=["違反を修正してから再実行してください"],
            )
            found.append((document, error))
    return found
