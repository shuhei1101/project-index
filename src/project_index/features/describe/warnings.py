"""引数なしの `describe` に添える警告。"""

from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

from project_index.features.admin.service import version_state
from project_index.features.describe.types import CollectedWarnings
from project_index.features.settings.query import SETTINGS_VERSION
from project_index.features.sources.types import SOURCE_CONFIG_VERSION

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.describe.source_checks import SourceCheck, SourceChecks
    from project_index.features.describe.types import WarningsMode
    from project_index.features.documents.types import SyncReport
    from project_index.features.settings.types import ExcludedRow, TerminalConfig
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import ServedSource
    from project_index.shared.source_access import SourceAccess

TERMINAL_LABEL = "端末の設定"
# `summary` で作業中の配信元の行をまとめたとき（省いた配信元が無いとき）の案内
DETAIL_NOTE = "1 件ごとの詳細は warnings: full、件数の内訳は check_project で確認できます"


def collect_warnings(
    available: list[SourceAccess],
    *,
    registry: SourceRegistry,
    checks: SourceChecks,
    terminal: TerminalConfig,
    mode: WarningsMode,
) -> CollectedWarnings:
    """使える配信元の配信元ごとの注意と配信元によらない注意を、注意の量に合わせて文と案内にする。"""
    match mode:
        case "none":
            # 注意も案内も出さない
            return CollectedWarnings()
        case "full":
            # 今までどおり使える配信元の全ての注意を 1 件 1 行で並べる
            return CollectedWarnings(
                warnings=_full_warnings(
                    available, registry=registry, checks=checks, terminal=terminal
                )
            )
        case "summary":
            return _summary_warnings(available, registry=registry, checks=checks, terminal=terminal)
        case _:
            assert_never(mode)


def _full_warnings(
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
    warnings.extend(_not_served_warnings(registry))
    return warnings


def _summary_warnings(
    available: list[SourceAccess],
    *,
    registry: SourceRegistry,
    checks: SourceChecks,
    terminal: TerminalConfig,
) -> CollectedWarnings:
    """作業中の配信元の注意を配信元ごとに 1 行へまとめ、作業中でない配信元の注意を省く。"""
    warnings: list[str] = []
    omitted = 0
    for item in available:
        source = registry.get(item.source_id)
        counts = _issue_counts(source, checks.get(item.source_id))
        old_version = (
            source.config.version
            if version_state(source.config.version, SOURCE_CONFIG_VERSION) == "old"
            else None
        )
        # 注意の無い配信元は、行も省いた数も持たない
        if not counts and old_version is None:
            continue
        if item.current:
            # 作業中の配信元: 件数を 1 行にまとめる
            warnings.append(_summary_line(item.source_id, counts, old_version))
        else:
            # 作業中でない配信元: 省いた数だけを数える
            omitted += 1
    summarized = bool(warnings)
    # 配信元によらない注意は 1 件 1 行のまま加える
    warnings.extend(_terminal_warnings(terminal))
    warnings.extend(_not_served_warnings(registry))
    return CollectedWarnings(
        warnings=warnings,
        note=_warnings_note(omitted, summarized=summarized),
        omitted_sources=omitted or None,
    )


def _issue_counts(source: ServedSource, check: SourceCheck | None) -> list[tuple[str, int]]:
    """配信元ごとの注意を、種類の名前と件数の並び（0 件の種類を除く）にする。"""
    counts: list[tuple[str, int]] = []
    # 最後の検査の結果が無い配信元は、検査の結果から求める注意を 0 件にする
    if check is not None:
        counts.extend(_sync_counts(check.report))
        counts.append(("エイリアスのキーの違反", len(check.report.alias_violations)))
        counts.append(("nav の警告", len(check.nav)))
        counts.append(("SQLite の行の警告", len(check.report.sqlite_warnings)))
    counts.append(("除外した行", len(source.excluded_rows)))
    return [(label, count) for label, count in counts if count]


def _summary_line(source_id: str, counts: list[tuple[str, int]], old_version: str | None) -> str:
    """作業中の配信元の注意を `{id}: {種類} {件数}・…` の 1 行にする。"""
    parts = [f"{label} {count}" for label, count in counts]
    # 設定のバージョンが古い配信元は、同じ行の末尾に加える
    if old_version is not None:
        parts.append(f"設定のバージョンが古い（{old_version}・読み込める {SOURCE_CONFIG_VERSION}）")
    return f"{source_id}: {'・'.join(parts)}"


def _warnings_note(omitted: int, *, summarized: bool) -> str | None:
    """`summary` の「注意」の最後に添える案内を作る。"""
    # 作業中でない配信元の注意を省いた
    if omitted:
        return (
            f"ほかの配信元 {omitted} 件の注意を省きました。"
            "1 件ごとの詳細とほかの配信元の注意は warnings: full、"
            "件数の内訳は check_project で確認できます"
        )
    # 省いた配信元は無いが、作業中の配信元の注意をまとめた
    if summarized:
        return DETAIL_NOTE
    return None


def _not_served_warnings(registry: SourceRegistry) -> list[str]:
    """検証で外した配信元（使える配信元かによらない）の警告の文を返却する。"""
    return [
        f"{status.id}: 配信していません（{status.errors[0].path}: {status.errors[0].rule}）。"
        "check_project で確認できます"
        for status in registry.statuses()
        if status.status == "not_served" and status.errors
    ]


def excluded_row_warnings(source_id: str, rows: Sequence[ExcludedRow]) -> list[str]:
    """行に閉じる違反で配信から除外した行ごとの警告の文を返却する。"""
    return [
        f"{source_id}: documents[{row.index}]（{row.kind}）を配信から除外しました"
        f"（{'・'.join(row.errors)}）。check_project で確認できます"
        for row in rows
    ]


def _sync_counts(report: SyncReport) -> list[tuple[str, int]]:
    """管理用の YAML と文書の同期のずれを、並びの名前と件数の並びにする。"""
    return [
        ("metadata の列の欠け", len(report.missing_refs)),
        ("管理用の YAML に無いファイル", len(report.unindexed_files)),
        ("ファイルが無い行", len(report.missing_body_files)),
        ("どの文書にも該当しない関連", len(report.unresolved_related)),
        ("2 つ以上の行が文書にするファイル", len(report.duplicate_files)),
        ("ID が重なる文書", len(report.duplicate_ids)),
        ("型に合わない共通のキー", len(report.mismatched_common_keys)),
    ]


def _sync_warnings(source_id: str, check: SourceCheck) -> list[str]:
    """管理用の YAML と文書の同期のずれを、種類ごとの件数の文にする。"""
    report = check.report
    counted = [
        f"{source_id}: {label}が {count} 件あります（check_project で確認できます）"
        for label, count in _sync_counts(report)
        if count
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
