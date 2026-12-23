"""配信元の読み込みと検証。"""

from __future__ import annotations

import contextlib
import logging
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, assert_never

from project_index.features.settings.types import (
    ExcludedRow,
    SourceEntry,
    SourceStatus,
)
from project_index.features.sources.assemble import (
    assemble_entry,
    assemble_source,
    assemble_values,
    compare_config_version,
    entry_default_ref_config,
    entry_storage_violations,
    read_configs,
    read_default_ref_config,
)
from project_index.features.sources.config_check import (
    SOURCE_SCHEMA,
    check_source_config,
    excluded_rows,
    source_schema_json,
    validate_source_config,
)
from project_index.features.sources.direct_commit_config import with_direct_commit
from project_index.features.sources.merge import merge_configs
from project_index.features.sources.script_check import check_scripts
from project_index.features.sources.temporary import (
    RETRY_NOTE,
    temporary_reason,
    temporary_violation,
    with_note,
)
from project_index.features.sources.types import SOURCE_CONFIG_VERSION, ServedSource
from project_index.integrations.git import GitError
from project_index.shared.errors import ValidationFailedError, Violation

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.schema_ref import (
        SchemaRefLookup,
    )
    from project_index.features.sources.types import ExclusionCheck

logger = logging.getLogger(__name__)


__all__ = [
    "SOURCE_CONFIG_VERSION",
    "SOURCE_SCHEMA",
    "assemble_source",
    "assemble_values",
    "check_scripts",
    "check_source_config",
    "compare_config_version",
    "excluded_rows",
    "load_source",
    "read_default_ref_config",
    "source_schema_json",
    "validate_source_config",
]


def _log_violations(source_id: str, violations: list[Violation]) -> None:
    """配信しない理由を、違反ごとに `{id}: {パス}: {理由}` でエラーログに書く。"""
    for violation in violations:
        logger.error("%s: %s: %s", source_id, violation.path, violation.rule)


def _log_excluded(source_id: str, rows: tuple[ExcludedRow, ...]) -> None:
    """除外した行の違反ごとに、配信を続けることをエラーログに書く。"""
    for row in rows:
        for error in row.errors:
            logger.error("%s: %s（この行だけを除外して配信を続けます）", source_id, error)


def _declared_version(files: list[Path]) -> str | None:
    """マージした設定が書いている `version`。読めない・書いていなければ `None`。"""
    values, violations = read_configs(files)
    if violations:
        return None
    version = merge_configs(values).get("version")
    return version if isinstance(version, str) and version.isdecimal() else None


def entry_source_id(entry: SourceEntry) -> str | None:
    """端末の設定の 1 行が指す配信元の ID（`id`、無ければディスクの設定を重ねた `name`）を返す。"""
    if entry.id is not None:
        return entry.id
    # 読めない設定のファイルは飛ばし、読めたファイルだけを重ねる
    values, _ = read_configs([Path(item).expanduser() for item in entry.config])
    name = merge_configs(values).get("name") if values else None
    return name if isinstance(name, str) else None


def load_source(
    entry: SourceEntry,
    *,
    index: int,
    lookup: SchemaRefLookup | None = None,
    unit: Callable[[], AbstractContextManager[None]] | None = None,
    exclusion_check: ExclusionCheck,
) -> tuple[ServedSource | None, SourceStatus]:
    """端末の設定の 1 行から配信元の設定を読んで検証し、配信中の配信元と状態を作る。

    `unit` は、文書の行 1 つ分のスキーマの確かめと読み込みを包む文脈を返す関数（配信元の一覧が休ませる単位）。
    """
    try:
        return _load(entry, index, lookup, unit or contextlib.nullcontext, exclusion_check)
    except GitError as error:
        if not error.temporary:
            raise
        # 配信元に及ぶ一時的な失敗: 再試行の対象の状態にする
        source_id = entry_source_id(entry) or f"sources[{index}]"
        violation = with_note(temporary_violation(f"sources[{index}]", error), RETRY_NOTE)
        _log_violations(source_id, [violation])
        return None, SourceStatus(
            id=source_id,
            index=index,
            status="not_served",
            errors=[violation],
            config=tuple(entry.config),
            retry_reason=temporary_reason([violation]),
        )


def _load(
    entry: SourceEntry,
    index: int,
    lookup: SchemaRefLookup | None,
    unit: Callable[[], AbstractContextManager[None]],
    exclusion_check: ExclusionCheck,
) -> tuple[ServedSource | None, SourceStatus]:
    """配信元の設定を読んで検証し、配信中の配信元と状態を作る（git の一時的な失敗は例外のまま送る）。"""
    fallback_id = entry.id or f"sources[{index}]"
    config_files = tuple(entry.config)
    # 端末の設定で無効な行は、設定を読まない
    if not entry.enabled:
        return None, SourceStatus(
            id=fallback_id, index=index, status="disabled", config=config_files
        )
    files = [Path(item).expanduser() for item in entry.config]
    storage = entry.storage.type if entry.storage is not None else None
    try:
        at = entry_default_ref_config(files[0], storage)
    except ValidationFailedError as error:
        _log_violations(fallback_id, error.violations)
        return None, SourceStatus(
            id=fallback_id,
            index=index,
            status="not_served",
            errors=error.violations,
            config=config_files,
        )
    served, config, violations = assemble_entry(
        files,
        source_id=entry.id,
        scope_read=entry.scope.read,
        scope_write=entry.scope.write,
        outside_read=entry.outside_read,
        at=at,
        lookup=lookup,
        storage=storage,
        unit=unit,
        exclusion_check=exclusion_check,
    )
    violations = entry_storage_violations(violations, index)
    source_id = entry.id or (config.name if config else fallback_id)
    if violations:
        _log_violations(source_id, violations)
        declared = _declared_version(files)
        if declared is not None and compare_config_version(declared) == "older":
            logger.error(
                "%s: 設定のバージョンが古いので、project-index migrate --source %s で移し替えられます",
                source_id,
                files[0],
            )
        return None, SourceStatus(
            id=source_id, index=index, status="not_served", errors=violations, config=config_files
        )
    if served is None or config is None:
        msg = "配信元の設定が読めていません"
        raise RuntimeError(msg)
    # 配信元の設定で無効
    if not config.enabled:
        return None, SourceStatus(id=source_id, index=index, status="disabled", config=config_files)
    # 設定のバージョンを比べる
    comparison = compare_config_version(config.version)
    config_version: tuple[str, str] | None = None
    match comparison:
        case "newer":
            violations = [Violation(path="version", rule="このサーバーより新しい設定です")]
            _log_violations(source_id, violations)
            return None, SourceStatus(
                id=source_id,
                index=index,
                status="not_served",
                errors=violations,
                config=config_files,
            )
        case "older":
            config_version = (config.version, SOURCE_CONFIG_VERSION)
            logger.warning(
                "配信元の設定のバージョンが古い（%s・設定 %s・サーバーが参照できる %s）",
                source_id,
                config.version,
                SOURCE_CONFIG_VERSION,
            )
        case "same":
            pass
        case _:
            assert_never(comparison)
    _log_excluded(source_id, served.excluded_rows)
    return with_direct_commit(served, entry), SourceStatus(
        id=source_id,
        index=index,
        status="serving",
        config_version=config_version,
        config=config_files,
        excluded_rows=served.excluded_rows,
        retry_reason=served.retry_reason,
    )
