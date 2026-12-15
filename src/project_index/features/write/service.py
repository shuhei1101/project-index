"""`write_docs`・`delete_docs` の処理。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from project_index.features.access.service import (
    resolve_write_target,
)
from project_index.features.seen.types import SessionKey
from project_index.features.write.types import (
    DeleteRequest,
    DeleteResult,
    WriteRequest,
    WriteResult,
)
from project_index.shared.errors import (
    Violation,
)

if TYPE_CHECKING:
    from project_index.features.documents.store import DocumentStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.locks import RepositoryLocks, SourceLocks
    from project_index.shared.deadline import CallLimits

from project_index.features.write.commit_run import delete_with_commit, write_with_commit
from project_index.features.write.commit_target import (
    commit_branch_lock,
    default_limits,
    remaining_sec,
)
from project_index.features.write.delete_apply import apply_deletes, remove_documents
from project_index.features.write.dispatch import (
    apply_operations,
    atomic_error,
    check_before_write,
    check_read_only,
    check_read_only_deletes,
    run_generators,
)
from project_index.features.write.operations import (
    OPERATIONS_MAX,
    check_operations,
    invalid_argument,
)
from project_index.features.write.session import WriteSession, unique_tables


def write_docs(
    request: WriteRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    seen: SeenStore,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    now: datetime | None = None,
    limits: CallLimits | None = None,
) -> WriteResult:
    """`write_docs` の要求を処理して書き込みの結果を返す。"""
    now = now or datetime.now(UTC)
    check_operations(request.operations)
    # 直コミット: 取り込み・書き込み・コミット・プッシュを 1 つの排他の中で進める
    if request.commit is not None:
        return write_with_commit(
            request,
            request.commit,
            registry=registry,
            store=store,
            checker=checker,
            seen=seen,
            locks=locks,
            repo_locks=repo_locks,
            timeout_sec=timeout_sec,
            now=now,
            limits=limits or default_limits(),
        )
    target = resolve_write_target(
        registry=registry, source=request.source, worktree=request.worktree, cwd=request.cwd
    )
    source = target.source
    key = SessionKey.of(request.session_id, request.agent_id)
    with (
        commit_branch_lock(repo_locks, target, limits),
        locks.hold(source.id, timeout=remaining_sec(limits)),
    ):
        session = WriteSession(
            store, target, deadline=None if limits is None else limits.write_deadline
        )
        # まとめて当てる要求: SQLite の表の行の種類への操作があれば、適用する前に断る
        if request.atomic:
            check_read_only(source, session.docs, request.operations)
        applied = apply_operations(
            session,
            checker,
            request.operations,
            seen.last_read(key, source.id),
            now,
            atomic=request.atomic,
        )
        results = applied.results
        if applied.failures and request.atomic:
            raise atomic_error(applied.failures)
        succeeded = [item for item in results if item.status != "failed"]
        if request.dry_run or not succeeded:
            return WriteResult(applied=False, results=results)
        check_before_write(limits)
        touched = session.write_pending()
        run_generators(
            target,
            unique_tables(applied.tables),
            touched,
            timeout_sec,
            None if limits is None else limits.respond_by,
        )
        seen.record_activity(key, source.id, [i for i in applied.ids if i], "edited")
        return WriteResult(applied=True, results=results)


def delete_docs(
    request: DeleteRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    limits: CallLimits | None = None,
) -> DeleteResult:
    """`delete_docs` の要求を処理して削除の結果を返す。"""
    if not 1 <= len(request.targets) <= OPERATIONS_MAX:
        raise invalid_argument(
            [
                Violation(
                    path="targets",
                    rule=f"1〜{OPERATIONS_MAX} 件にしてください（今: {len(request.targets)} 件）",
                    fix="対象を分けて呼んでください",
                )
            ]
        )
    # 直コミット: 取り込み・削除・コミット・プッシュを 1 つの排他の中で進める
    if request.commit is not None:
        return delete_with_commit(
            request,
            request.commit,
            registry=registry,
            store=store,
            checker=checker,
            locks=locks,
            repo_locks=repo_locks,
            timeout_sec=timeout_sec,
            limits=limits or default_limits(),
        )
    target = resolve_write_target(
        registry=registry, source=request.source, worktree=request.worktree, cwd=request.cwd
    )
    source = target.source
    with (
        commit_branch_lock(repo_locks, target, limits),
        locks.hold(source.id, timeout=remaining_sec(limits)),
    ):
        session = WriteSession(
            store, target, deadline=None if limits is None else limits.write_deadline
        )
        # SQLite の表の行の文書を消す対象があれば、消す前に断る
        check_read_only_deletes(source, session.docs, request.targets)
        deleted = apply_deletes(session, checker, request)
        if request.dry_run or not deleted.accepted:
            return DeleteResult(applied=False, results=deleted.results, unlinked=deleted.unlinked)
        check_before_write(limits)
        remove_documents(session, deleted.accepted)
        touched = session.write_pending()
        run_generators(
            target,
            unique_tables([source.table(d.kind) for d in deleted.accepted]),
            touched,
            timeout_sec,
            None if limits is None else limits.respond_by,
        )
        return DeleteResult(applied=True, results=deleted.results, unlinked=deleted.unlinked)
