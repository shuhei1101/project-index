"""クローンの手順書・エージェントフロー・判定フローチャートを組み込みの配信元にする。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from project_index.features.sources.assemble import assemble_values
from project_index.features.sources.service import entry_source_id
from project_index.features.sources.types import SOURCE_CONFIG_VERSION
from project_index.shared.narrowing import is_dict
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.settings.types import TerminalConfig
    from project_index.features.sources.types import ExclusionCheck, ServedSource
    from project_index.shared.json_types import YamlObject

__all__ = [
    "BUILTIN_REMOVED_KEYS",
    "BUILTIN_ROW_IDS",
    "BUILTIN_SCHEMA_PATH",
    "BUILTIN_SOURCE_ID",
    "load_builtin_source",
]

# 組み込みの配信元の ID と、端末の設定に同じ配信元の行があるかの照合に使用する ID
BUILTIN_SOURCE_ID = "project-index"
# クローンの `project-index.yaml` から取り出す `documents[]` の行の ID の並び（手順書・エージェントフロー・判定フローチャート）
BUILTIN_ROW_IDS = ("guide", "agent_flow", "flowchart")
# 取り出した行の `schema` を差し替える、クローンの直下からのスキーマのパス
BUILTIN_SCHEMA_PATH = "schemas/builtin-document.schema.yaml"
# 取り出した行から除く、配信元のスクリプトを指すキーの並び
BUILTIN_REMOVED_KEYS = ("validators", "converter", "after_write")


def load_builtin_source(
    terminal: TerminalConfig, *, exclusion_check: ExclusionCheck
) -> tuple[ServedSource | None, str | None]:
    """端末の設定に project-index の行が無いとき、クローンの 3 つの行だけを読み取りだけの配信元にする。"""
    # 端末の設定に同じ ID の行がある（無効な行を含む）: 組み込みの配信元を加えない
    if any(entry_source_id(entry) == BUILTIN_SOURCE_ID for entry in terminal.sources):
        return None, None
    config_file = terminal.clone / "project-index.yaml"
    rows = _builtin_rows(config_file)
    # 行を取り出せなかった: 理由を返して加えない
    if isinstance(rows, str):
        return None, rows
    values: YamlObject = {
        "version": SOURCE_CONFIG_VERSION,
        "name": BUILTIN_SOURCE_ID,
        "documents": [_with_builtin_schema(row) for row in rows],
    }
    served, _config, violations = assemble_values(
        values,
        root=terminal.clone,
        source_id=BUILTIN_SOURCE_ID,
        scope_read=[],
        scope_write=[],
        outside_read=True,
        storage="disk",
        builtin=True,
        exclusion_check=exclusion_check,
    )
    if violations:
        return None, f"{config_file}: {violations[0].path}: {violations[0].rule}"
    # 行に閉じる違反は、該当する行を除外した配信元になる: 一部の行だけでは加えない
    if served is not None and served.excluded_rows:
        return None, f"{config_file}: {served.excluded_rows[0].errors[0]}"
    return served, None


def _with_builtin_schema(row: YamlObject) -> YamlObject:
    """行のスキーマをクローンに同梱したものに差し替え、配信元のスクリプトを指すキーを除く。"""
    kept = {key: value for key, value in row.items() if key not in BUILTIN_REMOVED_KEYS}
    return {**kept, "schema": BUILTIN_SCHEMA_PATH}


def _builtin_rows(config_file: Path) -> list[YamlObject] | str:
    """クローンの設定から 3 つの行を `BUILTIN_ROW_IDS` の順に取り出す。取り出せなければ理由の文字列を返す。"""
    if not config_file.is_file():
        return f"{config_file} がありません"
    try:
        value = load_yaml(config_file.read_text(encoding="utf-8"), file=str(config_file))
    except YamlLoadError as error:
        return f"{config_file} を YAML として読み込めません（{error}）"
    documents = value.get("documents") if is_dict(value) else None
    rows = cast("list[object]", documents) if isinstance(documents, list) else []
    # 行の ID → 行（キーの検査は組み立ての検証が行う）
    found = {row.get("id"): cast("YamlObject", row) for row in rows if is_dict(row)}
    missing = [row_id for row_id in BUILTIN_ROW_IDS if row_id not in found]
    if missing:
        return f"{config_file} に documents の行 {'・'.join(missing)} がありません"
    return [found[row_id] for row_id in BUILTIN_ROW_IDS]
