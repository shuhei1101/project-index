"""管理の MCP の check_project の中身。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from project_index.features.admin.candidate import load_candidate
from project_index.features.admin.service import version_state
from project_index.features.admin.types import (
    SYNC_ITEMS_LIMIT,
    CheckProjectRequest,
    CheckProjectResult,
    CheckSync,
    ExcludedRowItem,
    ScriptErrorItem,
    SyncItem,
)
from project_index.features.documents.aliases import alias_schema_version
from project_index.features.documents.loader import collect_files
from project_index.features.documents.schema import records_item_schema, startup_schema
from project_index.features.documents.sqlite_documents import sqlite_root
from project_index.features.documents.sqlite_rows import inspect_table
from project_index.features.documents.sync import check_sync
from project_index.features.read.nav import (
    nav_warnings,
)
from project_index.features.sources.direct_commit_config import (
    direct_commit_checks,
    source_worktree_branches,
)
from project_index.features.sources.schema_ref import terminal_lookup
from project_index.features.sources.temporary import (
    RECHECK_NOTE,
    temporary_violation,
    with_note,
)
from project_index.features.sources.types import SOURCE_CONFIG_VERSION, ServedSource
from project_index.integrations.git import GitError
from project_index.shared.errors import (
    Violation,
)
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.server.deps import Handlers


def _registered_id(handlers: Handlers, root: Path) -> str | None:
    """端末の設定に、`config` の先頭のファイルのフォルダが同じ行があれば、その ID を返す。"""
    statuses = handlers.registry.statuses()
    for index, entry in enumerate(handlers.terminal.sources):
        if normalize_path(entry.config[0]).parent == root:
            if entry.id:
                return entry.id
            return statuses[index].id if index < len(statuses) else None
    return None


def _terminal_direct_commit_kinds(handlers: Handlers, root: Path) -> list[str]:
    """端末の設定の同じ配信元の行の `sources[].direct_commit.kinds` のキーを返す。"""
    for entry in handlers.terminal.sources:
        if normalize_path(entry.config[0]).parent == root:
            return list(entry.direct_commit.kinds)
    return []


def check_project(request: CheckProjectRequest, *, handlers: Handlers) -> CheckProjectResult:
    """端末の設定に無い配信元も含め、設定・スクリプト・索引の同期を検査する。"""
    candidate = load_candidate(
        request.path,
        config=request.config,
        lookup=terminal_lookup(handlers.terminal),
        storage=request.storage_type,
    )
    registered_id = _registered_id(handlers, candidate.root)
    state = (
        version_state(candidate.config_version, SOURCE_CONFIG_VERSION)
        if candidate.config_version is not None and candidate.config_version.isdecimal()
        else None
    )
    result = CheckProjectResult(
        path=str(candidate.root),
        registered_id=registered_id,
        config_version=candidate.config_version,
        version_state=state,
        violations=candidate.violations,
        missing_paths=[],
        script_errors=[
            ScriptErrorItem(script=item.path, reason=item.rule)
            for item in candidate.script_violations
        ],
        sync=None,
        alias_schema_version=alias_schema_version(),
    )
    # 配信元を組み立てられなかった（違反かスクリプトの失敗）ときは、ここまで
    source = candidate.source
    if source is None:
        return result
    # records の行のスキーマから 1 行のスキーマを取り出せない組み合わせは違反にする
    records_violations = _records_schema_violations(source)
    if records_violations:
        return replace(result, violations=records_violations)
    missing_paths = [
        pattern
        for table in source.config.documents
        for pattern in table.paths
        if not collect_files(source.root, table.model_copy(update={"paths": [pattern]}))
    ]
    report = check_sync(handlers.store, source)
    # SQLite の表の行: クローン本体のファイルで表と列を確かめる
    sqlite_violations: list[Violation] = []
    sqlite_warnings: list[Violation] = []
    for index, table in enumerate(source.config.documents):
        if table.sqlite is None:
            continue
        found, warned = inspect_table(sqlite_root(source), table, index)
        sqlite_violations.extend(found)
        sqlite_warnings.extend(warned)
    entries = (
        ("missing_refs", report.missing_refs),
        ("unindexed_files", report.unindexed_files),
        ("missing_body_files", report.missing_body_files),
        ("unresolved_related", report.unresolved_related),
        ("duplicate_files", report.duplicate_files),
        ("duplicate_ids", report.duplicate_ids),
        ("mismatched_common_keys", report.mismatched_common_keys),
    )
    items = [SyncItem(kind=kind, path=path) for kind, paths in entries for path in paths]  # pyright: ignore[reportArgumentType]
    # 直コミットの設定の、直コミットだけを断る違反と警告
    commit_violations, commit_warnings = _direct_commit_violations(
        source, _terminal_direct_commit_kinds(handlers, candidate.root)
    )
    # 行に閉じる違反は、配信では行だけを除外するので、違反と除外する行の両方に載せる
    row_violations = [
        Violation(path=path, rule=rule)
        for row in source.excluded_rows
        for path, _, rule in (error.partition(": ") for error in row.errors)
    ]
    return CheckProjectResult(
        path=result.path,
        registered_id=registered_id,
        config_version=candidate.config_version,
        version_state=state,
        violations=[
            *row_violations,
            *report.alias_violations,
            *sqlite_violations,
            *commit_violations,
        ],
        missing_paths=missing_paths,
        script_errors=[],
        sync=replace(CheckSync.of(report), items=items[:SYNC_ITEMS_LIMIT]),
        warnings=[*nav_warnings(handlers.store, source), *sqlite_warnings, *commit_warnings],
        excluded_rows=[ExcludedRowItem.of(row) for row in source.excluded_rows],
        alias_schema_version=alias_schema_version(),
    )


def _direct_commit_violations(
    source: ServedSource, terminal_kinds: list[str]
) -> tuple[list[Violation], list[Violation]]:
    """直コミットの設定の違反と警告を求める。ワークツリーの一覧の一時的な失敗は、設定を確認せずに違反 1 件にする。"""
    try:
        branches = source_worktree_branches(source)
    except GitError as error:
        if not error.temporary:
            raise
        return [with_note(temporary_violation("config[0]", error), RECHECK_NOTE)], []
    return direct_commit_checks(
        source.config, worktree_branches=branches, terminal_kinds=terminal_kinds
    )


def _records_schema_violations(source: ServedSource) -> list[Violation]:
    """`records` を持つ有効な行のうち、スキーマに `properties.{records}.items` が無い行の違反を返す。"""
    violations: list[Violation] = []
    for index, table in enumerate(source.config.documents):
        if not table.enabled or table.records is None:
            continue
        schema = startup_schema(source, table)
        if records_item_schema(schema, table.records) is None:
            violations.append(
                Violation(
                    path=f"documents[{index}].schema",
                    rule=(
                        f"records: {table.records} の行のスキーマに "
                        f"properties.{table.records}.items がありません"
                    ),
                )
            )
    return violations
