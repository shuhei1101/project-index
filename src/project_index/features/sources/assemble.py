"""配信元の設定の読み込みと、配信元の組み立て。"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, assert_never, cast

from project_index.features.history.query import read_file_at, resolve_ref
from project_index.features.sources.config_check import (
    CheckUnit,
    ReadRef,
    ReadText,
    classify_violations,
    commit_reader,
    disk_reader,
    excluded_rows,
    ref_reader,
    resolve_paths_base,
    validate_steps,
)
from project_index.features.sources.config_rows import (
    columns_schema,
)
from project_index.features.sources.merge import merge_configs
from project_index.features.sources.script_check import check_scripts, check_scripts_at
from project_index.features.sources.temporary import (
    RECHECK_NOTE,
    RETRY_NOTE,
    temporary_reason,
    temporary_violation,
    with_note,
)
from project_index.features.sources.types import SOURCE_CONFIG_VERSION, ServedSource, SourceConfig
from project_index.integrations.git import GitError, is_ignored, main_repo_root
from project_index.integrations.git import repo_root as git_repo_root
from project_index.shared.errors import ProjectIndexError, ValidationFailedError, Violation
from project_index.shared.narrowing import as_yaml_object, is_dict
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from project_index.features.settings.types import (
        StorageType,
    )
    from project_index.features.sources.schema_ref import (
        SchemaRefLookup,
    )
    from project_index.features.sources.types import ExclusionCheck
    from project_index.shared.json_types import YamlObject, YamlValue


def compare_config_version(version: str) -> Literal["same", "older", "newer"]:
    """配信元の設定のバージョンをサーバーの参照できるバージョンと比べる。"""
    mine, current = int(version), int(SOURCE_CONFIG_VERSION)
    if mine == current:
        return "same"
    return "older" if mine < current else "newer"


def read_configs(
    files: list[Path], first_text: str | None = None
) -> tuple[list[YamlObject], list[Violation]]:
    """設定の YAML を順に読む。無い・読めない・辞書でないファイルは違反にする。"""
    values: list[YamlObject] = []
    violations: list[Violation] = []
    for index, file in enumerate(files):
        path = f"config[{index}]"
        if index == 0 and first_text is not None:
            text = first_text
        elif file.is_file():
            text = file.read_text(encoding="utf-8")
        else:
            violations.append(Violation(path=path, rule=f"設定のファイルが無い: {file}"))
            continue
        try:
            value = load_yaml(text, file=str(file))
        except YamlLoadError as error:
            violations.append(Violation(path=path, rule=f"YAML として読み込めない: {error}"))
            continue
        if not is_dict(value):
            violations.append(Violation(path=path, rule=f"最上位が辞書ではない: {file}"))
            continue
        # YAML から読んだ辞書のキーは文字列
        values.append(cast("YamlObject", value))
    return values, violations


def _worktree_globs(patterns: list[str], base: Path) -> list[str]:
    """`worktrees` の glob を、リポジトリの直下からの絶対パスにする。"""
    result: list[str] = []
    for pattern in patterns:
        expanded = Path(pattern).expanduser()
        joined = expanded if expanded.is_absolute() else base / expanded
        result.append(os.path.normpath(joined.as_posix()))
    return result


def read_default_ref_config(first: Path) -> tuple[str, str] | None:
    """ディスクの先頭の設定の `default_ref` を読み、そのリビジョンの先頭の設定の commit と内容を返す。"""
    top = git_repo_root(first.parent)
    if top is None:
        return None
    try:
        value = load_yaml(first.read_text(encoding="utf-8"), file=str(first))
    except OSError, YamlLoadError:
        value = None
    configured = value.get("default_ref") if is_dict(value) else None
    default_ref = (
        configured
        if isinstance(configured, str)
        else SourceConfig.model_fields["default_ref"].default
    )
    try:
        commit = resolve_ref(top, default_ref, date_base=default_ref, argument="default_ref").commit
    except ProjectIndexError as error:
        rule = f"{default_ref} を解けません"
        raise ValidationFailedError(
            message=rule, violations=[Violation(path="default_ref", rule=rule)]
        ) from error
    relative = Path(os.path.abspath(first)).relative_to(top).as_posix()
    text = read_file_at(top, commit, relative)
    if text is None and first.is_file() and is_ignored(first, top):
        # どのブランチにも入らない設定は、ディスクの内容で組み立てる
        text = first.read_text(encoding="utf-8")
    if text is None:
        rule = f"{default_ref} に {relative} がありません"
        raise ValidationFailedError(
            message=rule, violations=[Violation(path="config[0]", rule=rule)]
        )
    return commit, text


def assemble_source(
    files: list[Path],
    *,
    source_id: str | None,
    scope_read: list[str],
    scope_write: list[str] | None,
    outside_read: bool = True,
    root_override: Path | None = None,
    lookup: SchemaRefLookup | None = None,
    storage: StorageType | None = None,
    exclusion_check: ExclusionCheck,
    temporary_note: str = RECHECK_NOTE,
) -> tuple[ServedSource | None, SourceConfig | None, list[Violation]]:
    """設定を読み、マージ・検証・スクリプトの確かめをして、配信中の配信元を作る。"""
    try:
        return assemble_entry(
            files,
            source_id=source_id,
            scope_read=scope_read,
            scope_write=scope_write,
            outside_read=outside_read,
            root_override=root_override,
            lookup=lookup,
            storage=storage,
            exclusion_check=exclusion_check,
            temporary_note=temporary_note,
        )
    except GitError as error:
        if not error.temporary:
            raise
        # 配信元に及ぶ一時的な失敗: 設定の違反と区別した違反 1 件にする
        return None, None, [with_note(temporary_violation("config[0]", error), temporary_note)]


def entry_default_ref_config(first: Path, storage: StorageType | None) -> tuple[str, str] | None:
    """行の読み書きの方法に従い、`default_ref` のリビジョンの先頭の設定を読む。"""
    # disk の行は Git を参照しないので、default_ref の設定を読まない
    if storage == "disk":
        return None
    return read_default_ref_config(first)


def entry_storage_violations(violations: list[Violation], index: int) -> list[Violation]:
    """読み書きの方法の違反を、端末の設定の行のキーのパスにする。"""
    return [
        Violation(path=f"sources[{index}].{item.path}", rule=item.rule, fix=item.fix)
        if item.path == "storage.type"
        else item
        for item in violations
    ]


def _storage_top(root: Path, storage: StorageType | None) -> tuple[Path | None, list[Violation]]:
    """読み書きの方法から、Git のリポジトリの直下（Git を参照しないときは None）を決める。"""
    match storage:
        # disk は Git の作業ツリーの中でも Git を参照しない
        case "disk":
            return None, []
        case "git" | None:
            pass
        case _:
            assert_never(storage)
    top = git_repo_root(root)
    # git を指定したのに Git の作業ツリーの外のフォルダ
    if storage == "git" and top is None:
        return None, [
            Violation(path="storage.type", rule="フォルダが Git の作業ツリーの中にありません")
        ]
    return top, []


def assemble_entry(
    files: list[Path],
    *,
    source_id: str | None,
    scope_read: list[str],
    scope_write: list[str] | None,
    outside_read: bool,
    root_override: Path | None = None,
    at: tuple[str, str] | None = None,
    lookup: SchemaRefLookup | None = None,
    storage: StorageType | None = None,
    unit: CheckUnit = contextlib.nullcontext,
    exclusion_check: ExclusionCheck,
    temporary_note: str = RETRY_NOTE,
) -> tuple[ServedSource | None, SourceConfig | None, list[Violation]]:
    """配信元の組み立て。`at` は（`default_ref` の commit, そのリビジョンの先頭の設定の内容）。"""
    values, violations = read_configs(files, at[1] if at else None)
    if violations:
        return None, None, violations
    root = root_override or files[0].parent
    return _build(
        merge_configs(values),
        files=files,
        root=root,
        source_id=source_id,
        scope_read=scope_read,
        # 書き込める作業場所を省いた行は、設定のフォルダに書き込める
        scope_write=list(scope_write) if scope_write else [str(root)],
        outside_read=outside_read,
        at=at,
        lookup=lookup,
        storage=storage,
        unit=unit,
        exclusion_check=exclusion_check,
        temporary_note=temporary_note,
    )


def assemble_values(
    values: YamlObject,
    *,
    root: Path,
    source_id: str | None,
    scope_read: list[str],
    scope_write: list[str],
    outside_read: bool,
    storage: StorageType | None,
    builtin: bool = False,
    exclusion_check: ExclusionCheck,
) -> tuple[ServedSource | None, SourceConfig | None, list[Violation]]:
    """マージ済みの設定の値を検証し、スクリプトを確認して配信中の配信元を作る。"""
    return _build(
        values,
        files=[],
        root=root,
        source_id=source_id,
        scope_read=scope_read,
        scope_write=scope_write,
        outside_read=outside_read,
        storage=storage,
        builtin=builtin,
        exclusion_check=exclusion_check,
    )


def _build(
    merged: YamlObject,
    *,
    files: list[Path],
    root: Path,
    source_id: str | None,
    scope_read: list[str],
    scope_write: list[str],
    outside_read: bool,
    at: tuple[str, str] | None = None,
    lookup: SchemaRefLookup | None = None,
    storage: StorageType | None = None,
    builtin: bool = False,
    unit: CheckUnit = contextlib.nullcontext,
    exclusion_check: ExclusionCheck,
    temporary_note: str = RETRY_NOTE,
) -> tuple[ServedSource | None, SourceConfig | None, list[Violation]]:
    """マージした設定の値から配信元を組み立てる（`scope_write` はそのまま使用する）。"""
    top, violations = _storage_top(root, storage)
    if violations:
        return None, None, violations
    commit = at[0] if at and top is not None else None
    read_text = commit_reader(root, top, commit) if top and commit else disk_reader(root)
    read_ref = ref_reader(lookup)
    steps = validate_steps(merged, read_text, read_ref, root, unit, exclusion_check=exclusion_check)
    checked = classify_violations(
        [(with_note(violation, temporary_note), scope) for violation, scope in steps]
    )
    # 配信元に及ぶ違反があれば、行に閉じる違反も含めて配信しない
    if checked.source:
        return None, None, [*checked.source, *(v for items in checked.rows.values() for v in items)]
    excluded = excluded_rows(merged, checked)
    config = SourceConfig.model_validate(_without_rows(merged, set(checked.rows)))
    if top is not None and commit is not None:
        violations = check_scripts_at(config, root, top, commit)
    else:
        violations = check_scripts(config, root=root)
    if violations:
        return None, config, violations
    main_root = main_repo_root(root) if top is not None else None
    base = main_root or top or root
    # 文書の基準のフォルダ（範囲は検証で確かめてある）。設定ファイルのフォルダはそこからの相対パスで持つ
    docs_root, _ = resolve_paths_base(config.paths_base, root, top)
    schemas = _row_schemas(config, read_text, read_ref, unit)
    served = ServedSource(
        id=source_id or config.name,
        root=docs_root,
        config_files=files,
        config=config,
        is_git=top is not None,
        repo_root=top,
        scope_read=list(scope_read),
        scope_write=list(scope_write),
        # disk は worktrees を使用しない
        worktree_globs=[] if storage == "disk" else _worktree_globs(config.worktrees, base),
        schemas=schemas,
        main_root=main_root,
        config_commit=commit,
        outside_read=outside_read,
        config_dir=PurePosixPath(root.relative_to(docs_root).as_posix()),
        storage=storage,
        builtin=builtin,
        excluded_rows=excluded,
        retry_reason=temporary_reason(v for items in checked.rows.values() for v in items),
    )
    return served, config, []


def _without_rows(merged: YamlObject, indexes: set[int]) -> YamlObject:
    """`documents[]` から番号の行を除外した設定の値を返す。"""
    if not indexes:
        return merged
    documents = cast("list[YamlValue]", merged.get("documents", []))
    return {
        **merged,
        "documents": [row for index, row in enumerate(documents) if index not in indexes],
    }


def _row_schemas(
    config: SourceConfig,
    read_text: ReadText,
    read_ref: ReadRef,
    unit: CheckUnit = contextlib.nullcontext,
) -> dict[str, YamlObject]:
    """種類の行ごとのスキーマを読む（ほかの配信元の参照は、検証で読んだ `$ref` まで解いたスキーマ）。"""
    schemas: dict[str, YamlObject] = {}
    for row in config.documents:
        # 文書の行 1 つ分のスキーマの読み込みを 1 件にする（配信元の一覧が休ませる単位）
        with unit():
            if row.sqlite is not None:
                # SQLite の表の行: 列の説明から作ったスキーマ
                schemas[row.id] = columns_schema(row)
            elif isinstance(row.schema_path, str):
                schemas[row.id] = as_yaml_object(load_yaml(read_text(row.schema_path) or ""))
            elif row.schema_path is not None:
                schemas[row.id] = read_ref(row.schema_path).schema
    return schemas
