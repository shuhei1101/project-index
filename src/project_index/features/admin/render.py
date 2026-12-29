"""管理の MCP の `format: markdown` の応答の文。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from project_index.features.admin.types import (
        CheckProjectResult,
        CheckSync,
        ReloadResult,
        ServerStatus,
        SourceState,
        WriteNavResult,
    )
    from project_index.shared.errors import Violation

TABLE_HEADER = ("| source | 状態 | 設定のバージョン | 索引の同期 |", "| --- | --- | --- | --- |")
LOADING_LINE = (
    "配信元: 読み込み中（読み込みが終わっていない配信元を指す文書の MCP の呼び出しは待たされます）"
)
CHECKING_CELL = "検査中"
CHECKING_LINE = "検査: 検査中（索引の同期の件数は検査が済んだ後に出ます）"
EXPORTING_LINE = (
    "リビジョンの書き出し: 書き出し中（書き出し中のリビジョンを読む要求は待たされます）"
)
SYNC_LABELS = {
    "missing_refs": "metadata の列の欠け",
    "unindexed_files": "管理用の YAML に無いファイル",
    "missing_body_files": "ファイルが無い行",
    "unresolved_related": "どの文書にも該当しない関連",
    "duplicate_files": "2 つ以上の行が文書にするファイル",
    "duplicate_ids": "ID が重なる文書",
    "mismatched_common_keys": "型に合わない共通のキー",
}


def _source_row(state: SourceState) -> str:
    """配信元の状態を表の 1 行にする。"""
    status: str = state.status
    if state.status == "not_served":
        status = f"{state.status}（{'、'.join(state.errors)}）"
    version = (
        "-" if state.config_version is None else f"{state.config_version}（{state.version_state}）"
    )
    # 配信中で同期の件数が無いのは、裏の検査がまだ済んでいないとき
    sync = CHECKING_CELL if state.status == "serving" else "-"
    if state.sync is not None:
        sync = str(
            state.sync.missing_refs
            + state.sync.unindexed_files
            + state.sync.missing_body_files
            + state.sync.unresolved_related
            + state.sync.duplicate_files
            + state.sync.duplicate_ids
            + state.sync.mismatched_common_keys
        )
    return f"| {state.id} | {status} | {version} | {sync} |"


# 実行中の要求の表の見出し
RUNNING_HEADER = [
    "| ツール | 配信元 | 実行スロット | 状態 | 経過秒 |",
    "| --- | --- | --- | --- | --- |",
]


# 除外した行の表の見出し
EXCLUDED_HEADER = ["| 配信元 | 行 | 種類 | 理由 |", "| --- | --- | --- | --- |"]
# 再試行中の配信元の表の見出し
RETRYING_HEADER = ["| 配信元 | 状態 | 理由 |", "| --- | --- | --- |"]
EXCLUDED_ROWS_LINE = "配信では次の行だけを除外します"


def _retrying_lines(sources: list[SourceState]) -> list[str]:
    """自動の再試行を待っている配信元があれば、その表の行を返す（無ければ空）。"""
    retrying = [state for state in sources if state.retry_reason is not None]
    if not retrying:
        return []
    rows = [f"| {item.id} | {item.status} | {item.retry_reason} |" for item in retrying]
    return ["", "再試行中の配信元:", "", *RETRYING_HEADER, *rows]


def render_status(status: ServerStatus) -> str:
    """サーバーの状態を Markdown にする。"""
    # 起動した commit があれば先頭 7 文字を添える
    process = f"pid {status.pid}"
    if status.commit is not None:
        process += f"・commit {status.commit[:7]}"
    lines = [
        f"{status.address} project-index {status.version}（{process}）",
        f"端末の設定: {status.terminal.file}（{status.terminal.version_state}）",
    ]
    # 裏の検査と書き出しの最中は、表の前にその旨を出す
    if status.checking:
        lines.append(CHECKING_LINE)
    if status.exporting:
        lines.append(EXPORTING_LINE)
    if status.loading:
        lines.append(LOADING_LINE)
    elif status.sources:
        lines.extend([*TABLE_HEADER, *(_source_row(state) for state in status.sources)])
    else:
        lines.append("配信元: なし")
    # 終わっていない要求があれば、配信元の表の後に表で出す
    if status.running:
        lines.extend(["", "実行中の要求:", "", *RUNNING_HEADER])
        lines.extend(
            f"| {item.tool} | {'・'.join(item.sources) or '-'} | {item.executor} "
            f"| {item.state} | {item.seconds:.1f} |"
            for item in status.running
        )
    # 行に閉じる違反で除外した行があれば、配信元の表の後に表で出す
    excluded = [(state.id, row) for state in status.sources for row in state.excluded_rows]
    if excluded:
        lines.extend(["", "除外した行:", "", *EXCLUDED_HEADER])
        lines.extend(
            f"| {source_id} | documents[{row.index}] | {row.kind} | {'<br>'.join(row.errors)} |"
            for source_id, row in excluded
        )
    lines.extend(_retrying_lines(status.sources))
    return "\n".join(lines)


def render_reload(result: ReloadResult) -> str:
    """再読み込みの結果を Markdown にする。"""
    not_served = "、".join(f"{item.id}（{'、'.join(item.errors)}）" for item in result.not_served)
    lines = [
        f"追加: {'、'.join(result.added) or 'なし'}",
        f"削除: {'、'.join(result.removed) or 'なし'}",
        f"配信していない: {not_served or 'なし'}",
    ]
    if result.sources:
        lines.extend([*TABLE_HEADER, *(_source_row(state) for state in result.sources)])
    return "\n".join(lines)


def _violation_line(item: Violation) -> str:
    """違反 1 件を `- {doc}: {path}: {rule}`（`doc` が無ければ `- {path}: {rule}`）にする。"""
    prefix = f"{item.doc}: " if item.doc else ""
    return f"- {prefix}{item.path}: {item.rule}"


def render_check(result: CheckProjectResult) -> str:
    """配信元の検査の結果を Markdown にする。"""
    registered = f"登録済み: {result.registered_id}" if result.registered_id else "未登録"
    version = (
        "-"
        if result.config_version is None
        else f"{result.config_version}（{result.version_state}）"
    )
    lines = [f"{result.path}（{registered}）", f"設定のバージョン: {version}"]
    lines.extend(_violation_lines(result))
    if result.alias_schema_version:
        lines.append(f"エイリアスのスキーマ: {result.alias_schema_version}")
    if result.missing_paths:
        lines.append(f"無いパス: {len(result.missing_paths)} 件")
        lines.extend(f"- {path}" for path in result.missing_paths)
    if result.script_errors:
        lines.append(f"スクリプトの失敗: {len(result.script_errors)} 件")
        lines.extend(f"- {item.script}: {item.reason}" for item in result.script_errors)
    if result.sync is not None:
        lines.extend(_sync_lines(result.sync))
    return "\n".join(lines)


def _violation_lines(result: CheckProjectResult) -> list[str]:
    """違反（無ければ「なし」）と警告の件数と行を作る。"""
    lines = [f"違反: {len(result.violations)} 件" if result.violations else "違反: なし"]
    lines.extend(_violation_line(item) for item in result.violations)
    # 行に閉じる違反は、配信ではその行だけを除外する
    if result.excluded_rows:
        lines.append(EXCLUDED_ROWS_LINE)
        lines.extend(f"- documents[{row.index}]（{row.kind}）" for row in result.excluded_rows)
    if result.warnings:
        lines.append(f"警告: {len(result.warnings)} 件")
        lines.extend(_violation_line(item) for item in result.warnings)
    return lines


def _sync_lines(sync: CheckSync) -> list[str]:
    """索引の同期のずれの件数と、ずれの項目（先頭だけのときはその旨）の行を作る。"""
    counts = {
        "missing_refs": sync.missing_refs,
        "unindexed_files": sync.unindexed_files,
        "missing_body_files": sync.missing_body_files,
        "unresolved_related": sync.unresolved_related,
        "duplicate_files": sync.duplicate_files,
        "duplicate_ids": sync.duplicate_ids,
        "mismatched_common_keys": sync.mismatched_common_keys,
    }
    gaps = [f"{SYNC_LABELS[kind]} {count} 件" for kind, count in counts.items() if count]
    lines = [f"索引の同期: {'、'.join(gaps) if gaps else 'ずれなし'}"]
    lines.extend(f"- {item.kind}: {item.path}" for item in sync.items)
    if len(sync.items) < sum(counts.values()):
        lines.append(f"（先頭 {len(sync.items)} 件）")
    return lines


def render_write_nav(result: WriteNavResult) -> str:
    """画面の構成の書き込みの結果を Markdown にする。"""
    lines = [
        f"{result.path} の nav を書き込みました",
        "| 条件 | タブ | 文書の数 |",
        "| --- | --- | --- |",
    ]
    lines.extend(
        f"| {json.dumps(count.filter, ensure_ascii=False) if count.filter is not None else '-'}"
        f" | {count.tab} | {count.count} |"
        for count in result.counts
    )
    if result.warnings:
        lines.append(f"警告: {len(result.warnings)} 件")
        lines.extend(f"- {item.path}: {item.rule}" for item in result.warnings)
    lines.extend(["```yaml", result.nav.rstrip("\n"), "```"])
    return "\n".join(lines)
