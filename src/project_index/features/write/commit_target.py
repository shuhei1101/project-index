"""直コミットの書き込む先と排他、書き換わる文書の種類の確認。"""

from __future__ import annotations

import contextlib
import fnmatch
import time
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.access import service as access_service
from project_index.features.access.service import resolve_write_target
from project_index.features.access.types import Target
from project_index.features.access.workplace import (
    base_of,
    committable_kinds,
    current_source,
    write_api_committable_kinds,
)
from project_index.features.write.commit_plan import (
    CommitPlan,
    resolve_commit_plan,
)
from project_index.features.write.commit_types import CommitDocumentsRequest
from project_index.features.write.locks import WriteLockKeys
from project_index.features.write.source_config import (
    check_source_config_permitted,
    source_config_relative_path,
)
from project_index.integrations.git import GitError, run_git
from project_index.shared.commit_errors import DirectCommitNotPermittedError
from project_index.shared.deadline import CallLimits, Deadline
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
)
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.documents.types import Document
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import (
        ServedSource,
    )
    from project_index.features.write.locks import RepositoryLocks
    from project_index.features.write.types import (
        CommitSpec,
        DeleteRequest,
        WriteRequest,
    )

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.write.commit_checks import (
    BodyChange,
    body_violations,
    secret_violations,
)

# 呼び出しが期限を渡さないとき（文書の MCP の外からの呼び出し）の書き込みの期限と応答の上限の既定値
DEFAULT_WRITE_DEADLINE_SEC = 32
DEFAULT_RESPOND_BY_SEC = 48


def default_limits() -> CallLimits:
    """直コミットの期限を、既定値で今から数える。"""
    started = time.monotonic()
    return CallLimits(
        write_deadline=Deadline(limit_sec=DEFAULT_WRITE_DEADLINE_SEC, started=started),
        respond_by=Deadline(limit_sec=DEFAULT_RESPOND_BY_SEC, started=started),
    )


def _git_common_dir(worktree: Path) -> Path:
    """ワークツリーのリポジトリ（`--git-common-dir` の絶対パス）を返す。"""
    output = run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=worktree)
    text = output if isinstance(output, str) else output.decode("utf-8")
    return Path(text.strip())


def _worktree_branch(worktree: Path) -> str | None:
    """ワークツリーの HEAD が指すブランチを返す（切り離した HEAD は `None`）。"""
    try:
        output = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=worktree)
    except GitError:
        return None
    text = output if isinstance(output, str) else output.decode("utf-8")
    return text.strip() or None


def commit_branch_lock(
    repo_locks: RepositoryLocks, target: Target, limits: CallLimits | None
) -> contextlib.AbstractContextManager[None]:
    """コミットするブランチのワークツリーへ書くときだけ、リポジトリの排他を返す。"""
    repo = _commit_branch_repo(target)
    # コミットするブランチ・上書きできるブランチを指すワークツリーでなければ握らない
    if repo is None:
        return contextlib.nullcontext()
    return repo_locks.hold(repo, timeout=remaining_sec(limits))


def _commit_branch_repo(target: Target) -> Path | None:
    """コミットするブランチ・上書きできるブランチを指すワークツリーなら、そのリポジトリを返す。"""
    settings = target.source.config.direct_commit
    if settings is None or target.worktree is None:
        return None
    branch = _worktree_branch(target.worktree)
    if branch is None or not (
        branch == settings.branch
        or any(fnmatch.fnmatchcase(branch, pattern) for pattern in settings.branches)
    ):
        return None
    return _git_common_dir(target.worktree)


def remaining_sec(limits: CallLimits | None) -> float | None:
    """書き込みの期限までの残りの秒数（期限を持たない呼び出しは None）。"""
    return None if limits is None else limits.write_deadline.remaining()


def write_lock_keys(
    request: WriteRequest | DeleteRequest | CommitDocumentsRequest, *, registry: SourceRegistry
) -> WriteLockKeys:
    """書き込み・削除・直コミットの要求が握る排他のキーを、書く場所を解いて返す。"""
    # 書き込みの API の直コミット: 書き込みと削除の直コミットと同じ計画のリポジトリ
    if isinstance(request, CommitDocumentsRequest):
        _source, plan, _committable = write_api_commit_target(registry, request)
        return WriteLockKeys(repo=plan.repo, source_id=plan.source_id)
    # 文書の MCP の直コミット: 文書の書き込みの直コミットと同じ計画のリポジトリ
    if request.commit is not None:
        _source, plan, _committable = commit_target(
            registry, request.source, request.cwd, request.commit
        )
        return WriteLockKeys(repo=plan.repo, source_id=plan.source_id)
    target = resolve_write_target(
        registry=registry, source=request.source, worktree=request.worktree, cwd=request.cwd
    )
    return WriteLockKeys(repo=_commit_branch_repo(target), source_id=target.source.id)


def commit_target(
    registry: SourceRegistry,
    source_id: str | None,
    cwd: str | None,
    commit: CommitSpec,
) -> tuple[ServedSource, CommitPlan, frozenset[str]]:
    """直コミットの配信元・計画と、作業場所から直コミットできる種類を決める。"""
    path = normalize_path(cwd) if cwd else None
    if source_id is None:
        current = current_source(registry.served(), path)
        if current is None:
            raise DirectCommitNotPermittedError(
                message=f"この作業場所（{cwd}）に作業中の配信元がありません",
                next_steps=["source に直コミットする配信元を指定してください"],
            )
        source = current[0]
    else:
        source = registry.get_for_docs(source_id)
    # 直コミットの設定とブランチ・ワークツリーを先に確かめる（通信しない）
    plan = resolve_commit_plan(source, commit)
    committable = committable_kinds(source, path)
    # どの種類も直コミットできない作業場所は、取得・取り込みの前に断る
    if not committable:
        kinds = list(source.config.direct_commit.kinds) if source.config.direct_commit else []
        raise DirectCommitNotPermittedError(
            message=(
                f"今の作業場所（{cwd}）から {source.id} の直コミットはできません"
                f"（種類: {', '.join(kinds)}）"
            ),
            source_id=source.id,
            kinds=kinds,
            next_steps=["端末の設定の sources[].direct_commit の呼べる作業場所を確認してください"],
        )
    return source, plan, committable


def commit_write_target(source: ServedSource, plan: CommitPlan) -> Target:
    """取り込んだ後のコミットするブランチのワークツリーの設定で、書く場所を作る（scope.write は確かめない）。"""
    reloaded = access_service.load_source_at(
        source, plan.worktree, exclusion_check=search_exclude_violations
    )
    return Target(reloaded, base_of(reloaded, plan.worktree), None, plan.worktree, "commit")


def check_commit_content(
    source: ServedSource,
    committable: frozenset[str],
    changed: list[tuple[int, str, str]],
    before: Mapping[str, Document],
    after: Mapping[str, Document],
    deleted: frozenset[str] = frozenset(),
) -> None:
    """書き換わる文書の種類が直コミットを許すか、本文を断る種類の本文と秘密の値を確かめる。"""
    settings = source.config.direct_commit
    allowed: set[str] = set(settings.kinds) if settings is not None else set()
    # 許可する種類のうち、この作業場所から呼べない種類
    blocked = sorted(
        {kind for _, _, kind in changed if kind in allowed and kind not in committable}
    )
    if blocked:
        raise DirectCommitNotPermittedError(
            message=f"{source.id} の {', '.join(blocked)} はこの作業場所から直コミットできません",
            source_id=source.id,
            kinds=blocked,
            next_steps=["端末の設定の sources[].direct_commit の呼べる作業場所を確認してください"],
        )
    violations: list[Violation] = []
    for index, doc_id, kind in changed:
        # 直コミットを許可していない種類
        if kind not in allowed:
            violations.append(
                Violation(
                    path="kind",
                    rule=f"{kind} は直コミットを許可していない種類です",
                    fix="作業 PR で書き込むか、配信元の設定の direct_commit.kinds を確認してください",
                    index=index,
                    doc=doc_id,
                )
            )
        violations.extend(
            body_violations(index, doc_id, kind, BodyChange(before, after, deleted), settings)
        )
        violations.extend(secret_violations(index, doc_id, before, after))
    if violations:
        raise ValidationFailedError(
            message=f"直コミットできない変更があります: {len(violations)} 件",
            violations=violations,
            next_steps=["違反を修正してから再実行してください"],
        )


def write_api_commit_target(
    registry: SourceRegistry, request: CommitDocumentsRequest
) -> tuple[ServedSource, CommitPlan, frozenset[str]]:
    """書き込みの API の直コミットの配信元・計画と、直コミットできる種類を決める。"""
    source = registry.get_for_docs(request.source)
    # 直コミットの設定とブランチ・ワークツリーを先に確かめる（通信しない）
    plan = resolve_commit_plan(source, request.commit)
    committable = write_api_committable_kinds(source)
    # 書き込みの API から直コミットできる種類が無い配信元は、書き込みと削除があれば取得・取り込みの前に断る
    if not committable and (request.writes or request.deletes):
        kinds = list(source.config.direct_commit.kinds) if source.config.direct_commit else []
        raise DirectCommitNotPermittedError(
            message=(
                f"書き込みの API から {source.id} の直コミットはできません"
                f"（種類: {', '.join(kinds)}。端末の設定の"
                " sources[].direct_commit.write_api_kinds に直コミットできる種類がありません）"
            ),
            source_id=source.id,
            kinds=kinds,
            next_steps=[
                "端末の設定の sources[].direct_commit.write_api_kinds に直コミットする種類を記載してください"
            ],
        )
    # 配信元の設定の書き換えは、許可と書き換えるファイルを取得・取り込みの前に確かめる
    if request.source_config is not None:
        check_source_config_permitted(source)
        source_config_relative_path(source)
    return source, plan, committable
