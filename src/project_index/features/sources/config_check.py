"""配信元の設定の検査。"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from project_index.features.history.query import read_file_at
from project_index.features.settings.query import load_terminal_config
from project_index.features.settings.types import (
    ExcludedRow,
    TerminalConfigInvalidError,
)
from project_index.features.sources.config_rows import (
    duplicate_ids,
    row_shape_violations,
)
from project_index.features.sources.row_check import row_violations
from project_index.features.sources.schema_ref import (
    RefSchema,
    SchemaRef,
    SchemaRefLookup,
    read_schema_ref,
    terminal_lookup,
)
from project_index.integrations.git import GitError
from project_index.integrations.git import repo_root as git_repo_root
from project_index.shared.errors import Violation
from project_index.shared.paths import normalize_path
from project_index.shared.schema_check import schema_violations
from project_index.shared.settings import SettingsEnvInvalidError, load_settings
from project_index.shared.yaml_io import load_yaml

if TYPE_CHECKING:
    from project_index.features.sources.types import ExclusionCheck
    from project_index.shared.json_types import YamlObject, YamlValue


SOURCE_SCHEMA = "schemas/project-index.schema.yaml"


SCRIPT_TABLES = ("validators", "converters", "generators")


def _source_schema() -> YamlObject:
    """配布に同梱した配信元の設定のスキーマを読む。"""
    text = resources.files("project_index").joinpath(SOURCE_SCHEMA).read_text(encoding="utf-8")
    # 同梱したスキーマの最上位は、キーが文字列の辞書
    return cast("YamlObject", load_yaml(text))


def _rows(value: YamlObject, key: str) -> list[YamlObject]:
    """スキーマの検査を通った設定の、行の配列のキーの値を返す（無ければ空）。"""
    # スキーマの検査を通った行の配列の要素は辞書
    return cast("list[YamlObject]", value.get(key, []))


def source_schema_json() -> str:
    """配信元の設定のスキーマを、配布する JSON Schema の文字列にする。"""
    return json.dumps(_source_schema(), ensure_ascii=False, indent=2) + "\n"


ReadText = Callable[[str], str | None]


def disk_reader(root: Path) -> ReadText:
    """配信元の直下からの相対パスのファイルをディスクから読む関数。"""

    def _read(relative: str) -> str | None:
        target = root / relative
        return target.read_text(encoding="utf-8") if target.is_file() else None

    return _read


def commit_reader(root: Path, repo: Path, commit: str) -> ReadText:
    """配信元の直下からの相対パスのファイルを、1 回だけ commit から読む関数。"""
    prefix = root.relative_to(repo) if root.is_relative_to(repo) else Path()
    cache: dict[str, str | None] = {}

    def _read(relative: str) -> str | None:
        if relative not in cache:
            path = (PurePosixPath(prefix.as_posix()) / relative).as_posix()
            cache[relative] = read_file_at(repo, commit, path)
        return cache[relative]

    return _read


type ReadRef = Callable[[SchemaRef], RefSchema]


# 文書の行 1 つ分のスキーマの確かめと読み込みを包む文脈を返す関数
type CheckUnit = Callable[[], AbstractContextManager[None]]


def _settings_lookup() -> SchemaRefLookup:
    """端末の設定のファイルから参照先の配信元の引き当てを作る（読めなければ何も引けない）。"""
    try:
        settings = load_settings()
        terminal = load_terminal_config(settings.config_file, settings=settings)
    except SettingsEnvInvalidError, TerminalConfigInvalidError:
        return lambda _source_id: None
    return terminal_lookup(terminal)


def ref_reader(lookup: SchemaRefLookup | None) -> ReadRef:
    """参照先のスキーマを 1 回の組み立ての中で 1 回だけ読む関数を返す。"""
    resolved: list[SchemaRefLookup] = [lookup] if lookup is not None else []
    cache: dict[SchemaRef, RefSchema] = {}
    # 一時的に失敗した参照先の配信元の ID → 例外（同じ参照先の残りの行を、git を呼ばずに同じ失敗にする）
    failed: dict[str, GitError] = {}

    def _read(ref: SchemaRef) -> RefSchema:
        # 端末の設定は、参照の行を初めて読むときだけ読む
        if not resolved:
            resolved.append(_settings_lookup())
        if ref.source in failed:
            raise failed[ref.source]
        if ref not in cache:
            try:
                cache[ref] = read_schema_ref(ref, lookup=resolved[0])
            except GitError as error:
                if error.temporary:
                    failed[ref.source] = error
                raise
        return cache[ref]

    return _read


def validate_source_config(
    value: YamlObject,
    *,
    root: Path,
    exclusion_check: ExclusionCheck,
    lookup: SchemaRefLookup | None = None,
) -> list[Violation]:
    """マージした設定をスキーマ・行の参照・ファイルの有無で確かめ、違反を全て返す。"""
    return _validate(
        value, disk_reader(root), ref_reader(lookup), root, exclusion_check=exclusion_check
    )


@dataclass(frozen=True)
class ConfigViolations:
    """配信元の設定の違反を、配信元に及ぶものと `documents[]` の行に閉じるものに分けたもの。"""

    # 1 件でもあれば配信元を配信しない
    source: tuple[Violation, ...]
    # `documents[]` の行の番号 → その行の違反
    rows: dict[int, tuple[Violation, ...]]


def check_source_config(
    value: YamlObject,
    *,
    root: Path,
    exclusion_check: ExclusionCheck,
    lookup: SchemaRefLookup | None = None,
) -> ConfigViolations:
    """マージした配信元の設定を検証し、違反を配信元に及ぶものと行に閉じるものに分ける。"""
    return classify_violations(
        validate_steps(
            value, disk_reader(root), ref_reader(lookup), root, exclusion_check=exclusion_check
        )
    )


def excluded_rows(value: YamlObject, violations: ConfigViolations) -> tuple[ExcludedRow, ...]:
    """行に閉じる違反を持つ行を、除外した行の並びにする（配信元に及ぶ違反があれば空）。"""
    if violations.source:
        return ()
    documents = _rows(value, "documents")
    return tuple(
        ExcludedRow(
            index=index,
            kind=str(documents[index]["id"]),
            errors=tuple(f"{item.path}: {item.rule}" for item in violations.rows[index]),
        )
        for index in sorted(violations.rows)
    )


# 違反の及ぶ範囲。`None` は配信元、整数はその番号の `documents[]` の行
type _Scope = int | None


_ROW_PATH = re.compile(r"documents\[(\d+)\]")


def _row_scope(violation: Violation) -> _Scope:
    """パスが `documents[{番号}]` で始まる違反はその行、ほかは配信元に及ぶ。"""
    found = _ROW_PATH.match(violation.path)
    return int(found.group(1)) if found else None


def classify_violations(steps: list[tuple[Violation, _Scope]]) -> ConfigViolations:
    """範囲つきの違反を、配信元に及ぶものと行ごとのものに分ける。"""
    rows: dict[int, list[Violation]] = {}
    source: list[Violation] = []
    for violation, scope in steps:
        if scope is None:
            source.append(violation)
        else:
            rows.setdefault(scope, []).append(violation)
    return ConfigViolations(
        source=tuple(source), rows={index: tuple(items) for index, items in rows.items()}
    )


def _validate(
    value: YamlObject,
    read_text: ReadText,
    read_ref: ReadRef,
    config_root: Path,
    unit: CheckUnit = contextlib.nullcontext,
    *,
    exclusion_check: ExclusionCheck,
) -> list[Violation]:
    """配信元の設定の検証を、ファイルを `read_text` で読んで行う。"""
    return [
        violation
        for violation, _ in validate_steps(
            value, read_text, read_ref, config_root, unit, exclusion_check=exclusion_check
        )
    ]


def validate_steps(
    value: YamlObject,
    read_text: ReadText,
    read_ref: ReadRef,
    config_root: Path,
    unit: CheckUnit = contextlib.nullcontext,
    *,
    exclusion_check: ExclusionCheck,
) -> list[tuple[Violation, _Scope]]:
    """配信元の設定を検証し、違反ごとに及ぶ範囲を添えて返す。"""
    violations = schema_violations(_source_schema(), value)
    # 行の形（SQLite の表の行かファイルの行か）の違反もスキーマの違反と一緒に返す
    violations.extend(row_shape_violations(value.get("documents", [])))
    # スキーマの違反があれば、全てを配信元に及ぶ違反としてここで返す
    if violations:
        return [(violation, None) for violation in violations]
    documents = _rows(value, "documents")
    # テーブルごとの ID の重なりは配信元に及ぶ
    tables = {"documents": documents}
    tables.update({name: _rows(value, name) for name in SCRIPT_TABLES})
    steps: list[tuple[Violation, _Scope]] = [
        (violation, None)
        for name, rows in tables.items()
        for violation in duplicate_ids(name, rows)
    ]
    ids = {name: {str(row.get("id")) for row in _rows(value, name)} for name in SCRIPT_TABLES}
    found = [
        violation
        for index, row in enumerate(documents)
        for violation in row_violations(read_text, read_ref, unit, index, row, ids, exclusion_check)
    ]
    steps.extend((violation, _row_scope(violation)) for violation in found)
    # paths_base の違反は配信元に及ぶ
    steps.extend(
        (violation, None)
        for violation in _paths_base_violations(_text(value.get("paths_base")), config_root)
    )
    return steps


def _text(value: YamlValue) -> str | None:
    """文字列の値を返す（文字列でなければ `None`）。"""
    return value if isinstance(value, str) else None


def _paths_base_violations(value: str | None, config_root: Path) -> list[Violation]:
    """`paths_base` が範囲の中かを確かめる（省いた設定はリポジトリの直下を求めずに返す）。"""
    if value is None:
        return []
    _, violations = resolve_paths_base(value, config_root, git_repo_root(config_root))
    return violations


def resolve_paths_base(
    value: str | None, config_root: Path, repo_root: Path | None
) -> tuple[Path, list[Violation]]:
    """`paths_base` を設定ファイルのフォルダから解き、範囲を確かめて基準のフォルダを返す。"""
    # 省いた設定: 設定ファイルのフォルダを基準にする
    if value is None:
        return config_root, []
    base = normalize_path(config_root / value)
    violations: list[Violation] = []
    # 無いフォルダ
    if not base.is_dir():
        violations.append(Violation(path="paths_base", rule=f"フォルダがありません: {value}"))
    # 設定ファイルのフォルダの下や横: 上のフォルダだけを基準にできる
    if not config_root.is_relative_to(base):
        violations.append(
            Violation(
                path="paths_base",
                rule=f"設定ファイルのフォルダかそれより上のフォルダを指してください: {value}",
            )
        )
    # Git の配信元でリポジトリの直下より上: default_ref の commit から読めない
    if repo_root is not None and not base.is_relative_to(repo_root):
        violations.append(
            Violation(path="paths_base", rule=f"リポジトリの外を指しています: {value}")
        )
    if violations:
        return config_root, violations
    return base, []
