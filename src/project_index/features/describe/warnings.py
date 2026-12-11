"""引数なしの `describe` に添える警告。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.admin.service import version_state
from project_index.features.settings.query import SETTINGS_VERSION
from project_index.features.sources.types import SOURCE_CONFIG_VERSION

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.describe.source_checks import SourceCheck, SourceChecks
    from project_index.features.settings.types import ExcludedRow, TerminalConfig
    from project_index.features.sources.registry import SourceRegistry
    from project_index.shared.source_access import SourceAccess

TERMINAL_LABEL = "端末の設定"


def collect_warnings(
    available: list[SourceAccess],
    *,
    registry: SourceRegistry,
    checks: SourceChecks,
    terminal: TerminalConfig,
) -> list[str]:
    """使える配信元の同期のずれ・古い設定と、端末の設定の古さ・配信していない配信元を警告の文にする。"""
    warnings: list[str] = []
    old_sources: list[str] = []
    config_warnings: list[str] = []
    for item in available:
        source = registry.get(item.source_id)
        if version_state(source.config.version, SOURCE_CONFIG_VERSION) == "old":
            old_sources.append(
                _old_version(item.source_id, source.config.version, SOURCE_CONFIG_VERSION)
            )
        # 配信元のファイルはたどらず、最後の検査の結果を読む
        check = checks.get(item.source_id)
        if check is None:
            continue
        warnings.extend(_sync_warnings(item.source_id, check))
        config_warnings.extend(_config_warnings(item.source_id, check))
    warnings.extend(old_sources)
    # 端末の設定の警告（使える配信元が無くても載せる）
    warnings.extend(_terminal_warnings(terminal))
    warnings.extend(config_warnings)
    # 行に閉じる違反で除外した行
    for item in available:
        source = registry.get(item.source_id)
        warnings.extend(excluded_row_warnings(source.id, source.excluded_rows))
    # 検証で外した配信元（使える配信元かによらない）
    warnings.extend(
        f"{status.id}: 配信していません（{status.errors[0].path}: {status.errors[0].rule}）。"
        "check_project で確認できます"
        for status in registry.statuses()
        if status.status == "not_served" and status.errors
    )
    return warnings


def excluded_row_warnings(source_id: str, rows: Sequence[ExcludedRow]) -> list[str]:
    """行に閉じる違反で配信から除外した行ごとの警告の文を返却する。"""
    return [
        f"{source_id}: documents[{row.index}]（{row.kind}）を配信から除外しました"
        f"（{'・'.join(row.errors)}）。check_project で確認できます"
        for row in rows
    ]


def _sync_warnings(source_id: str, check: SourceCheck) -> list[str]:
    """管理用の YAML と文書の同期のずれを、種類ごとの件数の文にする。"""
    report = check.report
    counted = [
        f"{source_id}: {label}が {len(values)} 件あります（check_project で確認できます）"
        for label, values in (
            ("metadata の列の欠け", report.missing_refs),
            ("管理用の YAML に無いファイル", report.unindexed_files),
            ("ファイルが無い行", report.missing_body_files),
            ("どの文書にも該当しない関連", report.unresolved_related),
            ("2 つ以上の行が文書にするファイル", report.duplicate_files),
            ("ID が重なる文書", report.duplicate_ids),
            ("型に合わない共通のキー", report.mismatched_common_keys),
        )
        if values
    ]
    # SQLite の表の行の警告: 件数にまとめず、行の id と理由を 1 件ずつ出す
    return [*counted, *(f"{source_id}: {warning}" for warning in report.sqlite_warnings)]


def _config_warnings(source_id: str, check: SourceCheck) -> list[str]:
    """エイリアスのキーの違反の件数と、nav の警告を文にする。"""
    warnings: list[str] = []
    if check.report.alias_violations:
        warnings.append(
            f"{source_id}: エイリアスのキーの違反が {len(check.report.alias_violations)} 件"
            "あります（check_project で確認できます）"
        )
    warnings.extend(f"{source_id}: {warning.path}: {warning.rule}" for warning in check.nav)
    return warnings


def _terminal_warnings(terminal: TerminalConfig) -> list[str]:
    """端末の設定のバージョンが古いことと、最上位の知らないキーを警告の文にする。"""
    warnings: list[str] = []
    if version_state(terminal.version, SETTINGS_VERSION) == "old":
        warnings.append(_old_version(TERMINAL_LABEL, terminal.version, SETTINGS_VERSION))
    if terminal.unknown_keys:
        warnings.append(
            f"{TERMINAL_LABEL}: {terminal.file} に project-index が知らないキーがあります"
            f"（{', '.join(terminal.unknown_keys)}）。値は使用しません"
        )
    return warnings


def _old_version(label: str, mine: str, current: str) -> str:
    """設定のバージョンが古いことを知らせる文を作る。"""
    return (
        f"{label}: 設定のバージョンが古い（{mine}・読み込める {current}）。"
        "project-index migrate で移し替えます"
    )
