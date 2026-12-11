"""`write_docs`・`delete_docs` の直コミット。"""

from __future__ import annotations

import contextlib
import dataclasses
from typing import TYPE_CHECKING

from project_index.features.seen.types import SessionKey
from project_index.features.write.commit_plan import (
    CommitPlan,
    DirtyFiles,
    check_clean,
)
from project_index.features.write.direct_commit import run_direct_commit
from project_index.features.write.types import (
    CommitSpec,
    DeleteRequest,
    DeleteResult,
    WriteRequest,
    WriteResult,
)
from project_index.shared.errors import (
    InvalidArgumentError,
    ProjectIndexError,
    ValidationFailedError,
    Violation,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime
    from pathlib import Path

    from project_index.features.documents.store import DocumentStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.delete_apply import DeletedDocuments
    from project_index.features.write.dispatch import AppliedOperations
    from project_index.features.write.locks import RepositoryLocks, SourceLocks
    from project_index.shared.deadline import CallLimits

from project_index.features.write.commit_checks import (
    deleted_documents,
    pending_paths,
    run_commit_generators,
    written_documents,
)
from project_index.features.write.commit_target import (
    check_commit_content,
    commit_target,
    commit_write_target,
)
from project_index.features.write.delete_apply import apply_deletes, remove_documents
from project_index.features.write.dispatch import (
    apply_operations,
    atomic_error,
    check_before_write,
    check_read_only,
    check_read_only_deletes,
    sqlite_documents,
)
from project_index.features.write.session import WriteSession, unique_tables


def _commit_arguments_error(*, atomic: bool) -> InvalidArgumentError:
    """`commit` と同時に指定できない引数（`atomic: false`・`worktree`）のエラーを作る。"""
    # atomic: false のときと worktree を渡したときで、断る理由を分ける
    rule = (
        "commit は atomic: true の書き込みだけで使用できます"
        if not atomic
        else "commit と worktree は同時に指定できません"
    )
    fix = (
        "atomic を省いてください"
        if not atomic
        else "worktree を省いてください（直コミットはコミットするブランチのワークツリーへ書きます）"
    )
    return InvalidArgumentError(
        message=rule, violations=[Violation(path="commit", rule=rule, fix=fix)]
    )


@contextlib.contextmanager
def commit_locks(
    repo_locks: RepositoryLocks,
    locks: SourceLocks,
    plan: CommitPlan,
    limits: CallLimits,
) -> Generator[None]:
    """リポジトリの排他、配信元の排他の順に握る。"""
    with (
        repo_locks.hold(plan.repo, timeout=limits.write_deadline.remaining()),
        locks.hold(plan.source_id, timeout=limits.write_deadline.remaining()),
    ):
        yield


def write_with_commit(
    request: WriteRequest,
    commit: CommitSpec,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    seen: SeenStore,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    now: datetime,
    limits: CallLimits,
) -> WriteResult:
    """`commit` を指定した `write_docs` を、取り込みからプッシュまで進める。"""
    if not request.atomic or request.worktree is not None:
        raise _commit_arguments_error(atomic=request.atomic)
    source, plan, committable = commit_target(registry, request.source, request.cwd, commit)
    # SQLite の表の行の種類への操作は、取得・取り込みの前に断る
    check_read_only(source, sqlite_documents(store, source), request.operations)
    key = SessionKey.of(request.session_id, request.agent_id)
    last_reads = seen.last_read(key, source.id)

    def prepare() -> tuple[WriteSession, AppliedOperations]:
        # 取り込んだ後の内容と設定で、操作を当てて直コミットの確認まで進める
        session = WriteSession(
            store, commit_write_target(source, plan), deadline=limits.write_deadline
        )
        before = dict(session.docs)
        applied = apply_operations(session, checker, request.operations, last_reads, now)
        if applied.failures:
            raise atomic_error(applied.failures)
        changed, before_by_new = written_documents(applied, before)
        check_commit_content(source, committable, changed, before_by_new, session.docs)
        return session, applied

    # 試しの書き込み: 取得・コミット・プッシュをせず、確認だけを行う
    if request.dry_run:
        with commit_locks(repo_locks, locks, plan, limits):
            _, applied = prepare()
        return WriteResult(applied=False, results=applied.results)
    done: list[AppliedOperations] = []

    def write_once(dirty: DirtyFiles) -> list[Path]:
        session, applied = prepare()
        check_clean(dirty, pending_paths(session, plan))
        check_before_write(limits)
        touched = session.write_pending()
        run_commit_generators(
            session.target, unique_tables(applied.tables), touched, timeout_sec, limits
        )
        done[:] = [applied]
        return touched

    with commit_locks(repo_locks, locks, plan, limits):
        result = run_direct_commit(plan, write_once, limits=limits)
    applied = done[0]
    seen.record_activity(key, source.id, [i for i in applied.ids if i], "edited")
    return WriteResult(applied=True, results=applied.results, commit=result)


def delete_with_commit(
    request: DeleteRequest,
    commit: CommitSpec,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    limits: CallLimits,
) -> DeleteResult:
    """`commit` を指定した `delete_docs` を、取り込みからプッシュまで進める。"""
    if not request.atomic or request.worktree is not None:
        raise _commit_arguments_error(atomic=request.atomic)
    source, plan, committable = commit_target(registry, request.source, request.cwd, commit)
    # SQLite の表の行の文書を消す対象は、取得・取り込みの前に断る
    check_read_only_deletes(source, sqlite_documents(store, source), request.targets)

    def prepare() -> tuple[WriteSession, DeletedDocuments]:
        # 取り込んだ後の内容と設定で、消す文書と参照を外す文書を決めて直コミットの確認まで進める
        session = WriteSession(
            store, commit_write_target(source, plan), deadline=limits.write_deadline
        )
        before = dict(session.docs)
        deleted = apply_deletes(session, checker, request)
        changed = deleted_documents(request, deleted, session)
        removed = frozenset(document.id for document in deleted.accepted)
        check_commit_content(source, committable, changed, before, session.docs, removed)
        remove_documents(session, deleted.accepted)
        return session, deleted

    if request.dry_run:
        with commit_locks(repo_locks, locks, plan, limits):
            _, deleted = prepare()
        return DeleteResult(applied=False, results=deleted.results, unlinked=deleted.unlinked)
    done: list[DeletedDocuments] = []

    def write_once(dirty: DirtyFiles) -> list[Path]:
        session, deleted = prepare()
        check_clean(dirty, pending_paths(session, plan))
        check_before_write(limits)
        touched = session.write_pending()
        tables = unique_tables([session.target.source.table(d.kind) for d in deleted.accepted])
        run_commit_generators(session.target, tables, touched, timeout_sec, limits)
        done[:] = [deleted]
        return touched

    with commit_locks(repo_locks, locks, plan, limits):
        result = run_direct_commit(plan, write_once, limits=limits)
    deleted = done[0]
    return DeleteResult(
        applied=True, results=deleted.results, unlinked=deleted.unlinked, commit=result
    )


def renamed_error(error: ProjectIndexError, name: str) -> ProjectIndexError:
    """違反のパスの `operations[{添字}]` を、書き込みの API の `writes`・`deletes` の添字にする。"""
    if not isinstance(error, InvalidArgumentError | ValidationFailedError):
        return error
    violations = [
        dataclasses.replace(
            violation,
            path=f"{name}[{violation.path.removeprefix('operations[')}"
            if violation.path.startswith("operations[")
            else violation.path,
        )
        for violation in error.violations
    ]
    return dataclasses.replace(error, violations=violations)
