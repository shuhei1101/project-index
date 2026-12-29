"""文書のメタデータの解決と、参照の欠けの確認。"""

from __future__ import annotations

from pathlib import PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from project_index.features.documents.field_paths import (
    AnyDepth,
    get_field,
    parse_field_path,
)
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Set

    from project_index.features.documents.types import Document
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlMapping, YamlObject, YamlValue

# 共通のキーの値の型。検索の使える項目の型と、結果の値を配列で返却するかを決める
type MetadataFieldType = Literal["string", "array", "number"]

# `documents[].metadata` で列名を対応づける共通のキー（エイリアスのキーを含む）と型
METADATA_FIELD_TYPES: Mapping[str, MetadataFieldType] = MappingProxyType(
    {
        "id": "string",
        "name": "string",
        "description": "string",
        "tags": "array",
        "main_tags": "array",
        "related": "array",
        "status": "string",
        "alias_type": "string",
        "aliases": "array",
        "command": "string",
        "cwd": "string",
        "url": "string",
        "avoid": "array",
        "skill": "string",
        "tool": "string",
        "path": "string",
        "port": "number",
        "replacement": "string",
        "visibility": "string",
    }
)
METADATA_KEYS = tuple(METADATA_FIELD_TYPES)


def resolve_metadata(data: YamlMapping, table: DocumentTable) -> YamlObject:
    """文書の行の `metadata` の列名の対応で、文書の内容から共通のキーの値を取る。"""
    result: YamlObject = {}
    for key in METADATA_KEYS:
        value = get_field(data, table.column(key))
        if value is not None:
            result[key] = cast("YamlValue", value)  # 文書の内容の値は YAML から読んだ値
    if table.alias_type is not None:
        result["alias_type"] = table.alias_type
    return result


def missing_ref_fields(data: YamlMapping, table: DocumentTable) -> list[tuple[str, str]]:
    """`metadata` に書いた列のうち、文書の内容に値が無い列を `(キー, 列名)` で返す。"""
    missing: list[tuple[str, str]] = []
    for key, column in table.metadata.items():
        # `**.` で始まる列: どの深さにも無いのは、集める列を持たない文書の正常な状態なので数えない
        if isinstance(parse_field_path(column)[0], AnyDepth):
            continue
        # 1 つの列を指す列: 値が無ければ記載漏れとして数える
        if get_field(data, column) is None:
            missing.append((key, column))
    return missing


def unresolved_related(metadata: YamlMapping, ids: Set[str]) -> list[str]:
    """`related` のうち、`to` が配信元の文書の ID の集合に無い関連の `to` を返す。"""
    rows: object = metadata.get("related")
    # related が配列でない: 照合する関連が無い
    if not is_list(rows):
        return []
    unresolved: list[str] = []
    for row in rows:
        # 文字列の to を持たない要素は関連の行ではない（related_links と同じ読み方）
        to = row.get("to") if is_dict(row) else None
        if not is_dict(row) or not isinstance(to, str):
            continue
        # 文字列の source を持つ関連は別の配信元を指すので照合しない
        if isinstance(row.get("source"), str):
            continue
        if to not in ids:
            unresolved.append(to)
    return unresolved


def is_markdown_body(document: Document) -> bool:
    """文書の本文が Markdown のファイルか（`body_path` の拡張子が `.md`）。"""
    return (
        document.body_path is not None and PurePosixPath(document.body_path).suffix.lower() == ".md"
    )
