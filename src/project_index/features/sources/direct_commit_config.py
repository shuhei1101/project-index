"""配信元の設定の direct_commit の検査と、直コミットの設定の組み立て。"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING

from project_index.integrations.git import GitError, worktree_heads
from project_index.shared.errors import Violation
from project_index.shared.paths import match_glob

if TYPE_CHECKING:
    from collections.abc import Iterable

    from project_index.features.settings.types import (
        SourceEntry,
    )
    from project_index.features.sources.types import ServedSource, SourceConfig


logger = logging.getLogger(__name__)


def direct_commit_checks(
    config: SourceConfig,
    *,
    worktree_branches: set[str],
    terminal_kinds: Iterable[str] = (),
    terminal_write_api_kinds: Iterable[str] = (),
    terminal_write_api_config: bool = False,
) -> tuple[list[Violation], list[Violation]]:
    """スキーマに合格した直コミットの設定の、直コミットだけを断る違反と警告を求める。"""
    settings = config.direct_commit
    if settings is None:
        return [], []
    known = {row.id for row in config.documents if row.enabled}
    violations = [
        Violation(
            path=f"direct_commit.kinds[{index}]",
            rule=f"{kind} は documents[] に無く、直コミットを断る",
            fix="documents[] の id を指定してください",
        )
        for index, kind in enumerate(settings.kinds)
        if kind not in known
    ]
    warnings: list[Violation] = []
    # コミットするブランチを指すワークツリーが無い
    if settings.branch not in worktree_branches:
        warnings.append(
            Violation(
                path="direct_commit.branch",
                rule=f"{settings.branch} を指すワークツリーが無いため、直コミットは断られる",
                fix=f"worktrees に該当する場所へ {settings.branch} のワークツリーを作ってください",
            )
        )
    # 端末の設定にだけある種類は使用しない
    warnings.extend(
        Violation(
            path=f"sources[].direct_commit.kinds.{kind}",
            rule=f"{kind} は配信元の direct_commit.kinds[] に無いため使用しない",
        )
        for kind in terminal_kinds
        if kind not in settings.kinds
    )
    warnings.extend(
        Violation(
            path=f"sources[].direct_commit.write_api_kinds[{index}]",
            rule=f"{kind} は配信元の direct_commit.kinds[] に無いため使用しない",
        )
        for index, kind in enumerate(terminal_write_api_kinds)
        if kind not in settings.kinds
    )
    # 端末の設定だけが配信元の設定の直コミットを許可している
    if terminal_write_api_config and not settings.config:
        warnings.append(
            Violation(
                path="sources[].direct_commit.write_api_config",
                rule="配信元の direct_commit.config が true でないため使用しない",
            )
        )
    return violations, warnings


def source_worktree_branches(source: ServedSource) -> set[str]:
    """配信元の worktrees に該当するワークツリーが指すブランチを返す。"""
    if source.repo_root is None:
        return set()
    try:
        heads = worktree_heads(source.repo_root)
    except GitError as error:
        # 一時的な失敗は、ワークツリーが無い結果と区別する
        if error.temporary:
            raise
        return set()
    return {branch for path, branch in heads if match_glob(path, source.worktree_globs)}


def with_direct_commit(source: ServedSource, entry: SourceEntry) -> ServedSource:
    """端末の設定の行の直コミットの作業場所と、直コミットだけを断る違反を配信元に持たせる。"""
    settings = source.config.direct_commit
    if settings is None:
        return source
    violations, warnings = direct_commit_checks(
        source.config,
        worktree_branches=source_worktree_branches(source),
        terminal_kinds=entry.direct_commit.kinds.keys(),
        terminal_write_api_kinds=entry.direct_commit.write_api_kinds,
        terminal_write_api_config=entry.direct_commit.write_api_config,
    )
    for item in violations:
        logger.error(
            "%s: %s: %s（配信を続け、直コミットだけを断る）", source.id, item.path, item.rule
        )
    for item in warnings:
        logger.warning("%s: %s: %s", source.id, item.path, item.rule)
    return dataclasses.replace(
        source,
        direct_commit_scope=list(entry.direct_commit.scope),
        direct_commit_kinds={
            kind: list(globs)
            for kind, globs in entry.direct_commit.kinds.items()
            if kind in settings.kinds
        },
        direct_commit_write_api_kinds=[
            kind for kind in entry.direct_commit.write_api_kinds if kind in settings.kinds
        ],
        direct_commit_on_conflict=entry.direct_commit.on_conflict,
        # 端末の設定と配信元の設定の両方で許可したときだけ、配信元の設定を直コミットできる
        direct_commit_write_api_config=entry.direct_commit.write_api_config and settings.config,
        direct_commit_problems=violations,
    )
