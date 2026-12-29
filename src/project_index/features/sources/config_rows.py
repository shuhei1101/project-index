"""配信元の設定の `documents[]` の行とテーブルの行に閉じる検査と、`sqlite` を持つ行の列の説明のスキーマ。"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from project_index.features.sources.json_columns import hoist_definitions
from project_index.shared.errors import Violation
from project_index.shared.narrowing import is_dict
from project_index.shared.schema_refs import resolve_schema_refs

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject, YamlValue

__all__ = [
    "FILE_ROW_REQUIRED_KEYS",
    "REFERENCES",
    "SQLITE_EXCLUSIVE_KEYS",
    "columns_schema",
    "document_row_violations",
    "duplicate_ids",
    "outside_root",
    "row_shape_violations",
    "sqlite_row_violations",
]

# 列の型 → 列の説明のスキーマの `type`（`json` は型を持たない）
COLUMN_SCHEMA_TYPES = {"text": "string", "integer": "integer", "real": "number"}


def outside_root(pattern: str) -> bool:
    """パスが `..` で配信元の外を指すか。"""
    return ".." in Path(pattern).parts


# SQLite の表の行が一緒に持てない、ファイルの行のキー
SQLITE_EXCLUSIVE_KEYS = (
    "paths",
    "exclude",
    "schema",
    "records",
    "body_file",
    "converter",
    "validators",
    "after_write",
    "writable",
)
# ファイルの行が持つ必須のキー
FILE_ROW_REQUIRED_KEYS = ("paths", "schema")


def row_shape_violations(documents: object) -> list[Violation]:
    """`documents[]` の行ごとに、SQLite の表の行とファイルの行のキーの組み合わせを確かめる。"""
    violations: list[Violation] = []
    # 配列でない値はスキーマの違反で返る
    if not isinstance(documents, list):
        return violations
    for index, row in enumerate(cast("list[object]", documents)):
        # 辞書でない行はスキーマの違反で返る
        if not is_dict(row):
            continue
        # YAML から読んだ辞書のキーは文字列
        violations.extend(_row_shape(index, cast("YamlObject", row)))
    return violations


def _row_shape(index: int, row: YamlObject) -> list[Violation]:
    """1 つの行の `sqlite` とファイルの行のキーの組み合わせの違反を返す。"""
    path = f"documents[{index}]"
    # SQLite の表の行: ファイルの行のキーを一緒に持てない
    if "sqlite" in row:
        both = [key for key in SQLITE_EXCLUSIVE_KEYS if key in row]
        if not both:
            return []
        return [
            Violation(
                path=path,
                rule=f"sqlite と一緒に記載できないキーがあります: {', '.join(both)}",
                fix="SQLite の表の行は sqlite だけで文書を決めます。ファイルの行のキーを削除してください",
            )
        ]
    # sqlite も paths も schema も持たない行: どちらの行かが決まらない
    if "paths" not in row and "schema" not in row:
        return [
            Violation(
                path=path,
                rule="sqlite か paths のどちらかが要ります",
                fix="ファイルの文書は paths と schema、SQLite の表の行は sqlite を記載してください",
            )
        ]
    # ファイルの行: paths と schema が要る
    return [
        Violation(path=f"{path}.{key}", rule="必須のキーが無い")
        for key in FILE_ROW_REQUIRED_KEYS
        if key not in row
    ]


def sqlite_row_violations(index: int, row: YamlObject) -> list[Violation]:
    """SQLite の表の行の `sqlite.file` が配信元の外を指していれば違反にする。"""
    sqlite = row.get("sqlite")
    file = str(sqlite.get("file", "")) if isinstance(sqlite, dict) else ""
    if not outside_root(file):
        return []
    return [
        Violation(path=f"documents[{index}].sqlite.file", rule=f"配信元の外を指しています: {file}")
    ]


def duplicate_ids(name: str, rows: Sequence[YamlObject]) -> list[Violation]:
    """テーブルの行の ID の重なりを違反にする。"""
    violations: list[Violation] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        row_id = str(row.get("id"))
        if row_id in seen:
            violations.append(
                Violation(path=f"{name}[{index}].id", rule=f"ID が重なっています: {row_id}")
            )
        seen.add(row_id)
    return violations


def _items(value: YamlValue) -> list[YamlValue]:
    """配列の値を返す（配列でなければ空）。"""
    return value if isinstance(value, list) else []


# `documents[]` の行の参照のキーと、参照先のテーブル
REFERENCES = (
    ("validators", "validators"),
    ("converter", "converters"),
    ("after_write", "generators"),
)


def document_row_violations(
    index: int, row: YamlObject, ids: dict[str, set[str]]
) -> list[Violation]:
    """`documents[]` の 1 行の、無い ID への参照・`body_file` の単独の記載・配信元の外を指すパスを違反にする。"""
    violations: list[Violation] = []
    for key, table in REFERENCES:
        refs = row.get(key, [])
        targets = [refs] if isinstance(refs, str) else _items(refs)
        for position, ref in enumerate(targets):
            if ref in ids[table]:
                continue
            # converter は 1 つの ID、それ以外は ID の配列
            path = f"documents[{index}].{key}" + ("" if key == "converter" else f"[{position}]")
            violations.append(
                Violation(
                    path=path, rule="存在しない ID", fix=f"{table}[] の ID を指してください: {ref}"
                )
            )
    if "body_file" in row and "records" not in row:
        violations.append(
            Violation(path=f"documents[{index}].body_file", rule="records と一緒に記載してください")
        )
    violations.extend(
        Violation(
            path=f"documents[{index}].paths[{position}]",
            rule=f"配信元の外を指しています: {pattern}",
        )
        for position, pattern in enumerate(_items(row.get("paths")))
        if outside_root(str(pattern))
    )
    return violations


def columns_schema(table: DocumentTable) -> YamlObject:
    """`columns[]` から、読み取り API と `describe` が返す JSON Schema を作る。"""
    properties: YamlObject = {}
    definitions: YamlObject = {}
    # `sqlite` を持たない行は列を持たない
    if table.sqlite is None:
        message = f"SQLite の表を指さない行です: {table.id}"
        raise ValueError(message)
    for index, column in enumerate(table.sqlite.columns):
        node: YamlObject = {"title": column.description}
        schema_type = COLUMN_SCHEMA_TYPES.get(column.type)
        if schema_type is not None:
            node["type"] = schema_type
        # 構造を宣言した JSON 列: 宣言に列の説明を重ね、定義は列ごとに重ならない名前で最上位に集める
        if column.json_options is not None:
            body, hoisted = hoist_definitions(
                f"{index}.{column.name}", column.json_options.definition
            )
            node = {**body, **node}
            definitions.update(hoisted)
        properties[column.name] = node
    schema: YamlObject = {"type": "object", "properties": properties}
    if not definitions:
        return schema
    # 宣言は定義のみを参照するため、ファイルを読まずに解く
    return resolve_schema_refs(
        {**schema, "$defs": definitions}, PurePosixPath(table.id), read=lambda _: None
    )
