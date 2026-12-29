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
    store.clear()
    checker.clear()
    converter.clear()
    # 裏の検査と書き出しは待たない
    recheck_sources(registry.served(), store=store, checks=checks, snapshots=snapshots)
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
    """配信元の一覧の変わった行だけを再読み込みし、変わっていない配信元のキャッシュを残す。"""
    # 前の配信元はオブジェクトのまま保持し、解放した後の同じ `id` を別の配信元に割り当てさせない
    before = registry.docs_served()
    statuses = registry.reload_changed(terminal)
    # 使い回した配信元は前と同じオブジェクトで、新しく読んだ配信元（毎回作り直す組み込みの配信元を含む）は別になる
    reused = {id(source) for source in before}
    fresh = [source for source in registry.docs_served() if id(source) not in reused]
    discard_source_caches(
        fresh,
        registry=registry,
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
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """変わった配信元と配信していない配信元のキャッシュのみを捨て、変わった配信元の検査と書き出しを裏で始める。"""
    served = {source.id for source in registry.docs_served()}
    # 起動の読み込みが終わっていない配信元: 前のプロセスが保存した変換の結果を残す
    loading = {
        status.id for status in registry.statuses_with_loading() if status.status == "loading"
    }
    kept = (served | loading) - {source.id for source in sources}
    store.retain_sources(kept)
    checker.retain_sources(kept)
    converter.retain_sources(kept)
    # 組み込みの配信元は検査しない
    targets = [source for source in sources if not source.builtin]
    return recheck_sources(targets, store=store, checks=checks, snapshots=snapshots)


def recheck_sources(
    sources: list[ServedSource],
    *,
    store: DocumentStore,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """渡した配信元の検査の結果を捨て、裏で検査と書き出しを始める。"""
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
