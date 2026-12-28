"""書き込みの API の直コミット（`commit_documents`）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from project_index.features.write.commit_types import (
    CommitDocumentsRequest,
    CommitDocumentsResult,
)
from project_index.features.write.conflict import (
    CONFLICT_ERRORS,
    run_conflict_script,
)
from project_index.features.write.direct_commit import (
    run_direct_commit,
)
from project_index.features.write.types import CommitResult
from project_index.shared.errors import (
    ProjectIndexError,
)
from project_index.shared.timeouts import timeout_limit

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.store import DocumentStore
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.locks import RepositoryLocks, SourceLocks
    from project_index.shared.deadline import CallLimits

from project_index.features.write.commit_documents_apply import check_commit_documents_size
from project_index.features.write.commit_documents_run import (
    CommitDocumentsRun,
    main_clone,
    protected_only,
)
from project_index.features.write.commit_run import commit_locks
from project_index.features.write.commit_target import default_limits, write_api_commit_target
from project_index.features.write.dispatch import (
    check_read_only,
    check_read_only_deletes,
    sqlite_documents,
)


def commit_documents(
    request: CommitDocumentsRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    state_dir: Path,
    reload_sources: Callable[[], object],
    now: datetime | None = None,
    limits: CallLimits | None = None,
) -> CommitDocumentsResult:
    """書き込みの API の要求を処理し、書き込みと削除を 1 つの直コミットにして結果を返す。"""
    pending = commit_documents_locked(
        request,
        registry=registry,
        store=store,
        checker=checker,
        locks=locks,
        repo_locks=repo_locks,
        timeout_sec=timeout_sec,
        state_dir=state_dir,
        now=now,
        limits=limits,
    )
    return finish_commit_documents(pending, reload_sources=reload_sources)


@dataclass(frozen=True, slots=True)
class CommitDocumentsPending:
    """排他の中の直コミットから直コミットの後処理へ渡す値（result・commit・conflicted のうち 1 つを持つ）。"""

    run: CommitDocumentsRun
    # 試しの書き込みの結果
    result: CommitDocumentsResult | None = None
    # プッシュした直コミットの結果
    commit: CommitResult | None = None
    # 衝突にした例外と、衝突したときのブランチとコミット（残せなかったときは None）
    conflicted: ProjectIndexError | None = None
    kept: tuple[str, str] | None = None


def commit_documents_locked(
    request: CommitDocumentsRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    locks: SourceLocks,
    repo_locks: RepositoryLocks,
    timeout_sec: float,
    state_dir: Path,
    now: datetime | None = None,
    limits: CallLimits | None = None,
) -> CommitDocumentsPending:
    """書き込みと削除の直コミットのうち排他の中の処理をし、排他を放して途中の結果を返す。"""
    limits = limits or default_limits()
    check_commit_documents_size(request)
    # SQLite の表の行の種類への操作は、取得・取り込みの前に断る
    early = registry.get_for_docs(request.source)
    sqlite_docs = sqlite_documents(store, early)
    check_read_only(early, sqlite_docs, request.writes, "writes")
    check_read_only_deletes(early, sqlite_docs, request.deletes, "deletes")
    source, plan, committable = write_api_commit_target(registry, request)
    run = CommitDocumentsRun(
        request=request,
        source=source,
        plan=plan,
        committable=committable,
        store=store,
        checker=checker,
        timeout_sec=timeout_sec,
        state_dir=state_dir,
        now=now or datetime.now(UTC),
        limits=limits,
    )
    # 試しの書き込み: 取得・コミット・プッシュをせず、確認だけを行う
    if request.dry_run:
        with commit_locks(repo_locks, locks, plan, limits):
            return CommitDocumentsPending(run=run, result=run.dry_run())
    with commit_locks(repo_locks, locks, plan, limits):
        try:
            return CommitDocumentsPending(
                run=run, commit=run_direct_commit(plan, run.write_once, limits=limits)
            )
        except CONFLICT_ERRORS as error:
            # 編集を始めたときのコミットが無い要求と、書き換えられないキーだけの違反は、今と同じに断る
            if request.base_commit is None or protected_only(error):
                raise
            return CommitDocumentsPending(
                run=run, conflicted=error, kept=run.keep(error, write=True)
            )


def finish_commit_documents(
    pending: CommitDocumentsPending, *, reload_sources: Callable[[], object]
) -> CommitDocumentsResult:
    """書き込みと削除の直コミットのうち排他を放した後の処理をし、結果を返す。"""
    # 試しの書き込み: 排他の中で作った結果をそのまま返す
    if pending.result is not None:
        return pending.result
    run = pending.run
    # 衝突した: 排他を放した後に、衝突したときのスクリプトを実行する
    if pending.conflicted is not None:
        script = None
        if run.source.direct_commit_on_conflict is not None:
            script_sec, script_key = run.timeout_sec, timeout_limit("script_sec")[1]
            limit_sec, limit_key = run.limits.respond_by.limited(script_sec, script_key)
            script = run_conflict_script(
                run.source.direct_commit_on_conflict,
                cwd=main_clone(run.plan),
                env=run.conflict_env(pending.kept),
                timeout_sec=limit_sec,
                limit_key=limit_key,
            )
        return run.finish_conflict(pending.kept, pending.conflicted, script)
    # プッシュした: 配信元の設定を書き換えたときは、排他を放した後に配信元を再読み込みする
    return run.result_of(
        applied=True,
        commit=cast("CommitResult", pending.commit),
        reloaded=run.reload_after_push(reload_sources),
    )
