"""配信元の設定の documents の行の検査。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import threading
from typing import TYPE_CHECKING, cast

from jsonschema.exceptions import SchemaError
from jsonschema.validators import Draft202012Validator

from project_index.features.sources.config_rows import (
    document_row_violations,
    outside_root,
    sqlite_row_violations,
)
from project_index.features.sources.schema_ref import (
    SchemaRef,
    SchemaRefError,
)
from project_index.shared.errors import Violation
from project_index.shared.narrowing import as_yaml_object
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
        schema = read_ref(SchemaRef.model_validate(value)).schema
    except SchemaRefError as error:
        return Violation(path=key_path, rule=error.rule)
    return _check_schema(key_path, schema)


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
    # SQLite の表の行: スキーマのファイルを持たないので、ファイルのパスだけを確かめる
    if "sqlite" in row:
        return [*violations, *sqlite_row_violations(index, row)]
    # 文書の行 1 つ分のスキーマの確かめを 1 件にする（配信元の一覧が休ませる単位）
    with unit():
        found = _schema_violation(read_text, read_ref, index, row["schema"])
    if found is not None:
        return [*violations, found]
    if "search_exclude" in row:
        return [
            *violations,
            *_search_exclude_violations(read_text, read_ref, index, row, exclusion_check),
        ]
    return list(violations)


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
    return _check_schema(key_path, load_yaml(read_text(relative) or ""))


# スキーマの内容のハッシュ → `check_schema` の違反の理由（違反が無ければ `None`）。内容だけで決まるので捨てない
_checked: dict[str, str | None] = {}


_checked_lock = threading.Lock()


def _database() -> sqlite3.Connection | None:
    """PoC: 検査の結果の保存先を開く（保存しない構成なら `None`）。"""
    path = os.environ.get("POC_STORE")
    if not path:
        return None
    connection = sqlite3.connect(f"{path}.checks", timeout=30, isolation_level=None)
    connection.execute("CREATE TABLE IF NOT EXISTS checks(key TEXT PRIMARY KEY, rule TEXT)")
    return connection


def _saved(key: str) -> tuple[bool, str | None]:
    """保存した検査の結果を返す。"""
    connection = _database()
    if connection is None:
        return False, None
    with contextlib.closing(connection):
        row = connection.execute("SELECT rule FROM checks WHERE key = ?", (key,)).fetchone()
    return (False, None) if row is None else (True, row[0])


def _save(key: str, rule: str | None) -> None:
    """検査の結果を保存する。"""
    connection = _database()
    if connection is not None:
        with contextlib.closing(connection):
            connection.execute("INSERT OR REPLACE INTO checks VALUES (?, ?)", (key, rule))


def _check_schema(key_path: str, schema: object) -> Violation | None:
    """スキーマが JSON Schema（Draft 2020-12）として正しいかを確かめる（同じ内容の結果は使い回す）。"""
    text = json.dumps(
        schema, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with _checked_lock:
        found = key in _checked
        rule = _checked.get(key)
    # PoC: 前の起動までに検査した結果を引く
    if not found:
        found, rule = _saved(key)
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
        _save(key, rule)
    return None if rule is None else Violation(path=key_path, rule=rule)
