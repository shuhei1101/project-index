"""管理の MCP の `status`・`reload`・`check_project`・`try_convert`・`write_nav` の中身。"""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.access.types import Target
from project_index.features.admin.types import (
    SYNC_ITEMS_LIMIT,
    CandidateSource,
    CheckProjectRequest,
    CheckProjectResult,
    CheckSync,
    ExcludedRowItem,
    NotServedItem,
    ReloadResult,
    ScriptErrorItem,
    ServerStatus,
    SourceState,
    SyncCounts,
    SyncItem,
    TerminalState,
    TryConvertRequest,
    TryConvertResult,
    VersionState,
)
from project_index.features.convert.service import ConvertService
from project_index.features.documents.aliases import alias_schema_version
from project_index.features.documents.loader import collect_files
from project_index.features.documents.schema import records_item_schema, startup_schema
from project_index.features.documents.sqlite_rows import inspect_table
from project_index.features.documents.store import check_sync, sqlite_root
from project_index.features.read.nav import (
    nav_warnings,
)
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.query import SETTINGS_VERSION, load_terminal_config
from project_index.features.sources.schema_ref import SchemaRefLookup, terminal_lookup
from project_index.features.sources.service import (
    assemble_source,
    direct_commit_checks,
    source_worktree_branches,
)
from project_index.features.sources.types import SOURCE_CONFIG_VERSION, ServedSource
from project_index.shared.errors import (
    ConfigNotFoundError,
    ConfigParseError,
    ConverterNotDefinedError,
    ConvertScriptError,
    DocumentNotFoundError,
    ValidationFailedError,
    Violation,
)
from project_index.shared.narrowing import is_dict
from project_index.shared.paths import normalize_path
from project_index.shared.version import RUNNING_VERSION
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from project_index.features.convert.types import Converted
    from project_index.features.documents.types import Document
    from project_index.features.settings.types import StorageType
    from project_index.features.sources.types import DocumentTable
    from project_index.server.deps import Handlers

logger = logging.getLogger(__name__)

CONFIG_FILE = "project-index.yaml"
# 移行の間だけ、`project-index.yaml` が無いフォルダで読む名前
LEGACY_CONFIG_FILE = "dev-docs.yaml"
DOCUMENT_SEPARATOR = "\n\n---\n\n"


def version_state(mine: str, current: str) -> VersionState:
    """設定のバージョンを project-index が参照できるバージョンと比べる。"""
    left, right = int(mine), int(current)
    if left == right:
        return "current"
    return "old" if left < right else "newer"


def _source_states(
    handlers: Handlers, *, with_sync: bool = True, loading: bool = False
) -> list[SourceState]:
    """登録簿の状態を配信元の状態の行にする。"""
    states: list[SourceState] = []
    # 配信元ごとの `default_ref` の commit を確かめず、いま配信中の組を読む
    served = {source.id: source for source in handlers.registry.served()}
    # 読み込み中は、読み込みが終わっていない行を `loading` で並べる
    statuses = (
        handlers.registry.statuses_with_loading() if loading else handlers.registry.statuses()
    )
    for status in statuses:
        # 配信中だけ、設定のバージョンの新旧と索引の同期の件数を持つ
        if status.status == "serving" and status.id in served:
            source = served[status.id]
            config_version = source.config.version
            # 裏で実行した検査の最後の結果を読み、配信元のファイルはたどらない。
            # 同期の件数を含めない指定（再読み込みの応答）のときは結果を参照しない
            check = handlers.checks.get(status.id) if with_sync else None
            states.append(
                SourceState(
                    id=status.id,
                    status="serving",
                    errors=[],
                    config_version=config_version,
                    version_state=version_state(config_version, SOURCE_CONFIG_VERSION),
                    sync=None if check is None else SyncCounts.of(check.report),
                    excluded_rows=[ExcludedRowItem.of(row) for row in status.excluded_rows],
                )
            )
            continue
        errors = [f"{item.path}: {item.rule}" for item in status.errors]
        states.append(
            SourceState(
                id=status.id,
                status=status.status,
                errors=errors,
                config_version=None,
                version_state=None,
                sync=None,
            )
        )
    return states


def get_status(handlers: Handlers) -> ServerStatus:
    """待ち受けのアドレス・バージョン・配信元ごとの状態を返す。"""
    port = handlers.terminal.listen_port
    loading = handlers.registry.loading
    return ServerStatus(
        address=f"http://{handlers.terminal.bind}:{port}/",
        version=RUNNING_VERSION,
        pid=os.getpid(),
        terminal=TerminalState(
            file=str(handlers.terminal.file),
            version_state=version_state(handlers.terminal.version, SETTINGS_VERSION),
        ),
        sources=_source_states(handlers, loading=loading),
        loading=loading,
        checking=handlers.checks.checking,
        exporting=handlers.snapshots.exporting,
        running=handlers.slots.running(),
        commit=handlers.restart.running_commit,
    )


def reload_config(handlers: Handlers) -> ReloadResult:
    """端末の設定と配信元の設定を再読み込みし、前後の差を返す。"""
    # 端末の設定の保存と同じロックの中で、一度に 1 つだけ再読み込みする
    with handlers.settings_lock:
        before = _serving_ids(handlers)
        terminal = load_terminal_config(handlers.terminal.file, settings=handlers.settings)
        statuses = handlers.reload_sources(terminal)
        after = [status.id for status in statuses if status.status == "serving"]
        result = ReloadResult(
            added=[source_id for source_id in after if source_id not in before],
            removed=[source_id for source_id in before if source_id not in after],
            not_served=[
                NotServedItem(
                    id=status.id, errors=[f"{item.path}: {item.rule}" for item in status.errors]
                )
                for status in statuses
                if status.status == "not_served"
            ],
            # 裏の検査が済んでいても、再読み込みの応答には同期の件数を含めない
            sources=_source_states(handlers, with_sync=False),
        )
    logger.info(
        "設定を再読み込みした（追加 %s・削除 %s・配信していない %s）",
        len(result.added),
        len(result.removed),
        len(result.not_served),
    )
    return result


def _serving_ids(handlers: Handlers) -> list[str]:
    """配信中の配信元の ID を `sources[]` の順に返す。"""
    return [status.id for status in handlers.registry.statuses() if status.status == "serving"]


def find_config_file(root: Path) -> Path:
    """配信元のフォルダの設定のファイルを、`project-index.yaml`・`dev-docs.yaml` の順に探す。"""
    file = root / CONFIG_FILE
    legacy = root / LEGACY_CONFIG_FILE
    # `project-index.yaml` が無く `dev-docs.yaml` がある: 移行前の名前を読む
    if not file.is_file() and legacy.is_file():
        return legacy
    return file


def _load_candidate(
    path: str,
    *,
    config: str | None,
    lookup: SchemaRefLookup | None = None,
    storage: StorageType | None = None,
) -> CandidateSource:
    """パスか書く前の設定の文字列から、端末の設定によらず配信元を組み立てる。"""
    target = normalize_path(path)
    # `.yaml` で終わるパスは設定のファイル、それ以外は配信元のフォルダ
    root, config_file = (
        (target.parent, target) if target.suffix == ".yaml" else (target, find_config_file(target))
    )
    if config is not None:
        text = config
    elif not config_file.is_file():
        raise ConfigNotFoundError(
            message=f"{config_file}: project-index.yaml がありません",
            path=str(config_file),
            next_steps=["/project-index:setup で配信元を追加してください"],
        )
    else:
        text = config_file.read_text(encoding="utf-8")
    try:
        value = load_yaml(text, file=str(config_file))
    except YamlLoadError as error:
        raise ConfigParseError(message=str(error), line=error.line, column=error.column) from error
    config_version = str(value["version"]) if is_dict(value) and "version" in value else None
    # 書く前の設定は、使い捨てのフォルダに書いて読む（相対パスは配信元のフォルダから解く）
    with tempfile.TemporaryDirectory() as directory:
        file = config_file
        if config is not None:
            file = Path(directory) / CONFIG_FILE
            file.write_text(text, encoding="utf-8")
        served, loaded, violations = assemble_source(
            [file],
            source_id=None,
            scope_read=[],
            scope_write=None,
            root_override=root,
            lookup=lookup,
            storage=storage,
            exclusion_check=search_exclude_violations,
        )
    if loaded is None:
        return CandidateSource(
            root=root,
            config_version=config_version,
            violations=violations,
            script_violations=[],
            source=None,
        )
    # スクリプトの確かめの失敗は、スクリプトのコマンドを違反の場所にして持つ
    script_violations = [
        Violation(path=_command(loaded, violation.path), rule=violation.rule)
        for violation in violations
    ]
    return CandidateSource(
        root=root,
        config_version=config_version,
        violations=[],
        script_violations=script_violations,
        source=served,
    )


def _command(config: object, key_path: str) -> str:
    """`converters[0]` のような場所から、スクリプトのコマンドを空白でつないだ文字列にする。"""
    table, _, rest = key_path.partition("[")
    rows = getattr(config, table, [])
    return " ".join(rows[int(rest.rstrip("]"))].run)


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
    candidate = _load_candidate(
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
    items = [SyncItem(kind=kind, path=path) for kind, paths in entries for path in paths]  # type: ignore[arg-type]
    counts = SyncCounts.of(report)
    # 直コミットの設定の、直コミットだけを断る違反と警告
    commit_violations, commit_warnings = direct_commit_checks(
        source.config,
        worktree_branches=source_worktree_branches(source),
        terminal_kinds=_terminal_direct_commit_kinds(handlers, candidate.root),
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
        sync=CheckSync(
            missing_refs=counts.missing_refs,
            unindexed_files=counts.unindexed_files,
            missing_body_files=counts.missing_body_files,
            unresolved_related=counts.unresolved_related,
            duplicate_files=counts.duplicate_files,
            duplicate_ids=counts.duplicate_ids,
            mismatched_common_keys=counts.mismatched_common_keys,
            items=items[:SYNC_ITEMS_LIMIT],
        ),
        warnings=[*nav_warnings(handlers.store, source), *sqlite_warnings, *commit_warnings],
        excluded_rows=[ExcludedRowItem.of(row) for row in source.excluded_rows],
        alias_schema_version=alias_schema_version(),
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


def _body_file_table(handlers: Handlers, target: Target, relative: str) -> DocumentTable | None:
    """本文のファイルが `relative` の文書を持つ、最初の有効な文書の行を返す。"""
    return next(
        (
            row
            for row in target.source.config.documents
            if row.enabled
            and row.body_file is not None
            and any(
                document.body_path == relative
                for document in handlers.store.load(target, kinds=[row.id]).documents
            )
        ),
        None,
    )


def _convert_once(handlers: Handlers, target: Target, documents: list[Document]) -> list[Converted]:
    """配信中の変換のキャッシュを汚さないよう、使い捨てのフォルダをキャッシュのフォルダにして変換する。"""
    with tempfile.TemporaryDirectory() as directory:
        converter = ConvertService(
            Path(directory), handlers.store, handlers.terminal.script_timeout_sec
        )
        converted = [converter.convert(target, document) for document in documents]
    for item in converted:
        if item.failure is not None:
            raise ConvertScriptError(
                message=f"{item.failure.reason}: {item.failure.detail}",
                script=item.failure.script or "",
            )
    return converted


def try_convert(request: TryConvertRequest, *, handlers: Handlers) -> TryConvertResult:
    """指した配信元のファイルを、配信元の変換で Markdown にする。"""
    candidate = _load_candidate(
        request.path, config=request.config, lookup=terminal_lookup(handlers.terminal)
    )
    source = candidate.source
    if source is None:
        count = len(candidate.violations) + len(candidate.script_violations)
        raise ValidationFailedError(
            message=f"{candidate.root}: 配信元の設定に違反が {count} 件あります",
            violations=[*candidate.violations, *candidate.script_violations],
            next_steps=["check_project で違反を確認してください"],
        )
    # 配信元の外を指すファイルは断る（文書のパスは基準のフォルダから解く）
    file = normalize_path(source.root / request.file)
    if not file.is_relative_to(source.root):
        raise DocumentNotFoundError(
            message=f"{request.file}: 配信元の外です", missing=[request.file]
        )
    # ファイルが範囲に当たり、除外に当たらない最初の文書の行を引く
    relative = file.relative_to(source.root).as_posix()
    table = next(
        (row for row in source.config.documents if row.enabled and row.matches(relative)), None
    )
    not_matched = DocumentNotFoundError(
        message=f"{request.file}: 文書の種類の範囲に該当する文書がありません",
        missing=[request.file],
    )
    target = Target(source, source.root, None, None, "read")
    # 当たる行が無ければ、本文のファイルが `file` の文書を持つ最初の行を引く
    table = table or _body_file_table(handlers, target, relative)
    if table is None:
        raise not_matched
    # 変換を持たない種類は Markdown にしない
    if table.converter is None:
        raise ConverterNotDefinedError(
            message=f"{table.id}: converters[] を指していない種類です", kind=table.id
        )
    documents = [
        document
        for document in handlers.store.load(target, kinds=[table.id]).documents
        if relative in (document.path, document.body_path)
    ]
    if not documents:
        raise not_matched
    converted = _convert_once(handlers, target, documents)
    return TryConvertResult(
        kind=table.id,
        converter=source.script("converters", table.converter).run[-1],
        markdown=DOCUMENT_SEPARATOR.join(item.markdown for item in converted),
    )
