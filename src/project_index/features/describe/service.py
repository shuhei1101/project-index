"""`describe` の処理。"""

from __future__ import annotations

from io import StringIO
from typing import TYPE_CHECKING

from ruamel.yaml import YAML

from project_index.features.access.service import resolve_read_targets
from project_index.features.access.workplace import (
    available_sources,
    committable_kinds,
    describe_workplace,
    outside_readable_sources,
)
from project_index.features.describe.types import (
    ColumnGuide,
    DescribeRequest,
    DirectCommitGuide,
    JsonColumnGuide,
    JsonField,
    KindSchemaResult,
    KindSummary,
    OutsideSource,
    SourceGuideResult,
    SourceListResult,
)
from project_index.features.describe.warnings import collect_warnings, excluded_row_warnings
from project_index.features.history.query import list_refs, list_worktrees
from project_index.features.search.fields import known_fields
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from project_index.features.access.types import Target
    from project_index.features.describe.source_checks import SourceChecks
    from project_index.features.documents.store import DocumentStore
    from project_index.features.settings.types import TerminalConfig
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import SqliteColumn
    from project_index.shared.json_types import YamlObject


def _dump_yaml(value: YamlObject) -> str:
    """スキーマを YAML の文字列にする。"""
    yaml = YAML(typ="safe", pure=True)
    yaml.default_flow_style = False
    yaml.allow_unicode = True
    stream = StringIO()
    yaml.dump(value, stream)
    return stream.getvalue()


def _source_list(
    request: DescribeRequest,
    registry: SourceRegistry,
    terminal: TerminalConfig,
    checks: SourceChecks,
) -> SourceListResult:
    """使える配信元の一覧と警告（`outside_scope` なら作業範囲の外で参照できる配信元も）を返す。"""
    if request.kind is not None:
        raise InvalidArgumentError(
            message="kind には source が要ります",
            violations=[
                Violation(
                    path="kind",
                    rule="kind には source が要ります",
                    fix="source も指定してください",
                )
            ],
        )
    # outside_scope を渡したときだけ、作業範囲の外で参照できる配信元を添える
    outside_sources = (
        [
            OutsideSource(
                id=source.id,
                description=source.config.description,
                when=list(source.config.when),
            )
            for source in outside_readable_sources(request.cwd, registry=registry)
        ]
        if request.outside_scope
        else None
    )
    available = available_sources(request.cwd, registry=registry)
    # 一覧に出した配信元の default_ref の進みは、待たずに裏で取り込む
    registry.refresh_later(
        [item.source_id for item in available] + [item.id for item in outside_sources or []]
    )
    collected = collect_warnings(
        available, registry=registry, checks=checks, terminal=terminal, mode=request.warnings
    )
    return SourceListResult(
        workplace=describe_workplace(request.cwd, registry=registry),
        sources=available,
        outside_sources=outside_sources,
        warnings=collected.warnings,
        warnings_note=collected.note,
        warnings_omitted_sources=collected.omitted_sources,
    )


def _direct_commit_guide(target: Target, cwd: str | None) -> DirectCommitGuide | None:
    """今の作業場所から直コミットできる種類があれば、直コミットの案内を作る。"""
    settings = target.source.config.direct_commit
    kinds = committable_kinds(target.source, normalize_path(cwd) if cwd else None)
    if settings is None or not kinds:
        return None
    return DirectCommitGuide(
        branch=settings.branch,
        branches=list(settings.branches),
        kinds=[kind for kind in settings.kinds if kind in kinds],
        metadata_only_kinds=[kind for kind in settings.metadata_only_kinds if kind in kinds],
    )


def _source_guide(
    store: DocumentStore, target: Target, cwd: str | None = None
) -> SourceGuideResult:
    """配信元の説明書と種類の一覧（Git の配信元はブランチ・タグ・ワークツリーも）を返す。"""
    source = target.source
    kinds = [
        KindSummary(
            id=table.id,
            description=str(store.schema(target, table.id).get("description") or table.title or ""),
            sqlite=table.sqlite is not None,
        )
        for table in source.config.documents
        if table.enabled
    ]
    refs: dict[str, list[str]] | None = None
    worktrees = None
    if source.is_git:
        listed = list_refs(source, commits=0)
        refs = {
            "branches": [item.name for item in listed.branches],
            "tags": [item.name for item in listed.tags],
        }
        worktrees = list_worktrees(source)
    return SourceGuideResult(
        source_id=source.id,
        instructions=source.config.instructions,
        when=list(source.config.when),
        kinds=kinds,
        outside_scope=target.outside_scope,
        refs=refs,
        worktrees=worktrees,
        direct_commit=_direct_commit_guide(target, cwd),
        warnings=excluded_row_warnings(source.id, source.excluded_rows),
    )


def _column_guides(columns: list[SqliteColumn], schema: YamlObject) -> list[ColumnGuide]:
    """列の説明に、構造を宣言した JSON 列の宣言と列内のキーを添える。"""
    fields = known_fields([schema])
    return [
        ColumnGuide(
            name=column.name,
            type=column.type,
            description=column.description,
            json=None
            if column.json_options is None
            else JsonColumnGuide(
                schema=column.json_options.definition,
                fields=[
                    JsonField(name=path, type=field_type)
                    for path, field_type in fields.items()
                    if path.startswith((f"{column.name}.", f"{column.name}[]"))
                ],
            ),
        )
        for column in columns
    ]


def _kind_schema(store: DocumentStore, target: Target, kind: str) -> KindSchemaResult:
    """種類のスキーマを、スキーマのファイルの文字列とともに返す。"""
    table = target.source.table(kind)
    schema = store.schema(target, table.id)
    # SQLite の表の行: スキーマのファイルの代わりに列の説明を返す
    if table.sqlite is not None:
        return KindSchemaResult(
            source_id=target.source.id,
            kind=table.id,
            schema_text="",
            schema=schema,
            metadata=dict(table.metadata),
            outside_scope=target.outside_scope,
            columns=_column_guides(table.sqlite.columns, schema),
        )
    schema_text = ""
    # ほかの配信元のリビジョンを指す行は、`$ref` まで解いたスキーマを YAML にして返す
    if not isinstance(table.schema_path, str):
        schema_text = _dump_yaml(schema)
    else:
        schema_file = store.read_root(target) / target.source.config_path(table.schema_path)
        if schema_file.is_file():
            schema_text = schema_file.read_text(encoding="utf-8")
    return KindSchemaResult(
        source_id=target.source.id,
        kind=table.id,
        schema_text=schema_text,
        schema=schema,
        metadata=dict(table.metadata),
        outside_scope=target.outside_scope,
    )


def describe(
    request: DescribeRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    terminal: TerminalConfig,
    checks: SourceChecks,
) -> SourceListResult | SourceGuideResult | KindSchemaResult:
    """`describe` の要求を処理して結果を返す。"""
    if request.source is None:
        return _source_list(request, registry, terminal, checks)
    target = resolve_read_targets(
        registry=registry,
        source=request.source,
        worktree=request.worktree,
        cwd=request.cwd,
        outside_scope=request.outside_scope,
    )[0]
    if request.kind is None:
        return _source_guide(store, target, request.cwd)
    return _kind_schema(store, target, request.kind)
