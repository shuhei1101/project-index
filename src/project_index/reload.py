"""配信元の再読み込みと、配信元の内容をキャッシュした部品のキャッシュの破棄・裏の検査と書き出し。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import threading

    from project_index.features.convert.service import ConvertService
    from project_index.features.describe.source_checks import SourceCheck, SourceChecks
    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.settings.types import SourceStatus, TerminalConfig
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import ServedSource
    from project_index.features.validation.service import DocumentChecker


logger = logging.getLogger(__name__)


def reload_sources(
    terminal: TerminalConfig,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> list[SourceStatus]:
    """配信元の一覧を再読み込みし、配信元の内容をキャッシュした部品のキャッシュを捨てる。"""
    statuses = registry.reload(terminal)
    # 裏の検査と書き出しは待たない
    discard_source_caches(
        registry.served(),
        store=store,
        checker=checker,
        converter=converter,
        checks=checks,
        snapshots=snapshots,
    )
    return statuses


def reload_changed_sources(
    terminal: TerminalConfig,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> list[SourceStatus]:
    """配信元の一覧の変わった行だけを再読み込みし、新しく読んだ配信元だけでキャッシュを作り直す。"""
    before = {id(source) for source in registry.served()}
    statuses = registry.reload_changed(terminal)
    # 使い回した配信元は検査のキャッシュが今のままなので、新しく読んだ配信元だけを検査する
    fresh = [source for source in registry.served() if id(source) not in before]
    discard_source_caches(
        fresh,
        store=store,
        checker=checker,
        converter=converter,
        checks=checks,
        snapshots=snapshots,
    )
    return statuses


def discard_source_caches(
    sources: list[ServedSource],
    *,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """配信元の内容をキャッシュした部品のキャッシュと検査の結果を捨て、裏で検査と書き出しを始める。"""
    store.clear()
    checker.clear()
    converter.clear()
    # 応答の索引の同期の件数を検査の前の状態（null）にする
    checks.forget(source.id for source in sources)
    return check_and_export_later(sources, store=store, checks=checks, snapshots=snapshots)


def check_and_export_later(
    sources: list[ServedSource],
    *,
    store: DocumentStore,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """渡した配信元を裏で検査し、検査の終了を待たずに Git の配信元の default_ref の commit を裏で書き出す。"""
    checks.refresh_later(store, sources)
    # Git の配信元だけが default_ref の commit を持つ
    targets = [
        (source.repo_root, source.config_commit)
        for source in sources
        if source.repo_root is not None and source.config_commit is not None
    ]
    return snapshots.checkout_later(targets)


def log_source_check(source: ServedSource, check: SourceCheck) -> None:
    """1 つの配信元の検査の結果のうち、ずれと警告をログに書く。"""
    report = check.report
    for label, values in (
        ("metadata の列の欠け", report.missing_refs),
        ("管理用の YAML に無いファイル", report.unindexed_files),
        ("ファイルが無い行", report.missing_body_files),
        ("どの文書にも該当しない関連", report.unresolved_related),
        ("2 つ以上の行が文書にするファイル", report.duplicate_files),
        ("ID が重なる文書", report.duplicate_ids),
        ("型に合わない共通のキー", report.mismatched_common_keys),
        ("SQLite の表の行の警告", report.sqlite_warnings),
    ):
        if values:
            logger.warning(
                "%s: %s %d 件: %s", report.source_id, label, len(values), "、".join(values)
            )
    for violation in report.alias_violations:
        logger.warning(
            "%s: エイリアスのキーの違反: %s: %s: %s",
            report.source_id,
            violation.doc,
            violation.path,
            violation.rule,
        )
    for warning in check.nav:
        logger.warning("%s: nav: %s: %s", source.id, warning.path, warning.rule)
