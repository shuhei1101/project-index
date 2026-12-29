"""配信元の設定の documents の行の検査。"""

from __future__ import annotations

import threading
from importlib import metadata
from typing import TYPE_CHECKING, cast

from jsonschema.exceptions import SchemaError
from jsonschema.validators import Draft202012Validator

from project_index.features.sources.config_rows import (
    document_row_violations,
    outside_root,
    sqlite_row_violations,
)
from project_index.features.sources.json_columns import outside_refs
from project_index.features.sources.schema_ref import (
    SchemaRef,
    SchemaRefError,
)
from project_index.features.sources.temporary import temporary_violation
from project_index.integrations.git import GitError
from project_index.shared.errors import Violation
from project_index.shared.hashing import typed_hash
from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.sources.config_check import CheckUnit, ReadRef, ReadText
    from project_index.features.sources.types import ExclusionCheck
    from project_index.shared.json_types import YamlObject


def _file_violation(
    read_text: ReadText, key_path: str, relative: str, what: str
) -> Violation | None:
    """設定が指すファイルが配信元の下にあり、YAML として解析できるかを確かめる。"""
    if outside_root(relative):
        return Violation(path=key_path, rule=f"配信元の外を指しています: {relative}")
    text = read_text(relative)
    if text is None:
        return Violation(path=key_path, rule=f"{what}のファイルが無い: {relative}")
    try:
        load_yaml(text, file=relative)
    except YamlLoadError as error:
        return Violation(path=key_path, rule=f"{what}を YAML として読み込めない: {error}")
    return None


def _schema_violation(
    read_text: ReadText,
    read_ref: ReadRef,
    index: int,
    value: object,
) -> Violation | None:
    """行の `schema` が読めて JSON Schema として正しいかを確かめる。"""
    key_path = f"documents[{index}].schema"
    # 相対パスは配信元の下のファイルを読む
    if isinstance(value, str):
        found = _file_violation(read_text, key_path, value, "スキーマ")
        return found if found is not None else _check_schema_file(read_text, key_path, value)
    # オブジェクトはほかの配信元のリビジョンのスキーマを読む
    try:
        found = read_ref(SchemaRef.model_validate(value))
    except SchemaRefError as error:
        return Violation(path=key_path, rule=error.rule)
    return _check_schema(key_path, found.schema, found.schema_hash)


def row_violations(
    read_text: ReadText,
    read_ref: ReadRef,
    unit: CheckUnit,
    index: int,
    row: YamlObject,
    ids: dict[str, set[str]],
    exclusion_check: ExclusionCheck,
) -> list[Violation]:
    """文書の行 1 つ分の違反を返す。"""
    violations = document_row_violations(index, row, ids)
    # SQLite の表の行: スキーマのファイルを持たないので、ファイルのパスと JSON 列の宣言だけを確かめる
    if "sqlite" in row:
        return [
            *violations,
            *sqlite_row_violations(index, row),
            *_json_column_violations(index, row),
        ]
    # 文書の行 1 つ分のスキーマの確かめを 1 件にする（配信元の一覧が休ませる単位）
    with unit():
        try:
            found = _schema_violation(read_text, read_ref, index, row["schema"])
        except GitError as error:
            if not error.temporary:
                raise
            # 一時的な失敗: この行のみに及ぶ違反にし、ほかの行の検証を続ける
            found = temporary_violation(f"documents[{index}].schema", error)
    if found is not None:
        return [*violations, found]
    if "search_exclude" in row:
        return [
            *violations,
            *_search_exclude_violations(read_text, read_ref, index, row, exclusion_check),
        ]
    return list(violations)


def _json_column_violations(index: int, row: YamlObject) -> list[Violation]:
    """SQLite の表の行の、JSON 列の構造の誤った宣言を違反にする。"""
    violations: list[Violation] = []
    columns = as_yaml_list(as_yaml_object(row["sqlite"]).get("columns"))
    for position, item in enumerate(columns):
        column = as_yaml_object(item)
        if "json" not in column:
            continue
        key_path = f"documents[{index}].sqlite.columns[{position}].json"
        # json 以外の型（省略は text）の列は、宣言の中を確かめずに違反にする
        if column.get("type") != "json":
            violations.append(Violation(path=key_path, rule="type が json の列だけに記載できます"))
            continue
        schema = as_yaml_object(as_yaml_object(column["json"]).get("schema"))
        violations.extend(_declaration_violations(f"{key_path}.schema", schema))
    return violations


def _declaration_violations(key_path: str, schema: YamlObject) -> list[Violation]:
    """宣言が JSON Schema として正しく、`$ref` が宣言内の定義だけを指すかを確かめる。"""
    found = _check_schema(key_path, schema, typed_hash(schema))
    if found is not None:
        return [found]
    return [
        Violation(path=key_path, rule=f"$ref は宣言の $defs にある定義だけを指せます: {ref}")
        for ref in outside_refs(schema)
    ]


def _search_exclude_violations(
    read_text: ReadText,
    read_ref: ReadRef,
    index: int,
    row: YamlObject,
    exclusion_check: ExclusionCheck,
) -> list[Violation]:
    """行の `search_exclude` を、行のスキーマから作った使える項目で確かめる。"""
    value = row["schema"]
    schema = (
        load_yaml(read_text(value) or "")
        if isinstance(value, str)
        else read_ref(SchemaRef.model_validate(value)).schema
    )
    return exclusion_check(
        row["search_exclude"], f"documents[{index}].search_exclude", as_yaml_object(schema)
    )


def _check_schema_file(read_text: ReadText, key_path: str, relative: str) -> Violation | None:
    """スキーマのファイルが JSON Schema（Draft 2020-12）として正しいかを確かめる。"""
    schema = load_yaml(read_text(relative) or "")
    return _check_schema(key_path, schema, typed_hash(schema))


# スキーマの内容のハッシュ → `check_schema` の違反の理由（違反が無ければ `None`）。内容だけで決まるので捨てない
_checked: dict[str, str | None] = {}


# `check_schema` を呼んだ結果のうち、`take_schema_results` で取り出していないもの
_unsaved: dict[str, str | None] = {}


# `_checked`・`_unsaved` の読み書きを守る
_checked_lock = threading.Lock()


# メタスキーマの検査の結果を変えうる、検査に使用するライブラリのバージョン
_JSONSCHEMA_VERSION = metadata.version("jsonschema")


def seed_schema_results(results: Mapping[str, str | None]) -> None:
    """前の起動までに保存したスキーマの検査結果を取り込む。"""
    with _checked_lock:
        for key, rule in results.items():
            _checked.setdefault(key, rule)


def take_schema_results() -> dict[str, str | None]:
    """前回の呼び出しの後に検査した結果を返却する。"""
    with _checked_lock:
        results = dict(_unsaved)
        _unsaved.clear()
        return results


def _check_schema(key_path: str, schema: object, schema_hash: str) -> Violation | None:
    """スキーマが JSON Schema（Draft 2020-12）として正しいかを確かめる（同じ内容の結果は使い回す）。"""
    key = typed_hash([_JSONSCHEMA_VERSION, schema_hash])
    with _checked_lock:
        found = key in _checked
        rule = _checked.get(key)
    # 初めての内容: メタスキーマで検査して結果を記録する
    if not found:
        rule = None
        try:
            # 辞書・真偽値でない値も、メタスキーマの検査に渡して SchemaError の理由を得る
            Draft202012Validator.check_schema(cast("Mapping[str, object] | bool", schema))
        except SchemaError as error:
            rule = f"スキーマが正しくありません: {error.message}"
        with _checked_lock:
            _checked[key] = rule
            _unsaved[key] = rule
    return None if rule is None else Violation(path=key_path, rule=rule)
