from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.search.fields import field_values, heading_lines, known_fields
from project_index.features.search.types import Heading

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.shared.json_types import YamlObject


def test_field_values(make_document: Callable[..., Document]) -> None:
    """項目の種類ごとの値（正常系）。"""
    # 準備
    document = make_document(
        metadata={"tags": ["a", "b"]},
        data={"owner": {"name": "x"}},
        body="# 見出し",
    )
    # 実行
    tags = field_values(document, "tags")
    owner = field_values(document, "owner.name")
    chars = field_values(document, "@chars")
    missing = field_values(document, "missing")
    # 検証
    assert tags == ["a", "b"]
    assert owner == ["x"]
    assert chars == [5]
    assert missing == []


def test_heading_lines() -> None:
    """階層とコードブロック（正常系）。"""
    # 準備
    lines = ["# a", "", "## b ##", "```", "## c", "```", "### d"]
    # 実行
    result = heading_lines(lines)
    # 検証
    assert result == [
        Heading(line=1, level=1, text="a"),
        Heading(line=3, level=2, text="b"),
        Heading(line=7, level=3, text="d"),
    ]


def test_field_values_when_columns(make_document: Callable[..., Document]) -> None:
    """行の metadata で対応付けた列の値（正常系）。"""
    # 準備
    document = make_document(metadata={"name": "a"}, data={"section": "使い方", "title": "b"})
    columns = {"category": "section", "name": "title"}
    # 実行
    category = field_values(document, "category", columns=columns)
    name = field_values(document, "name", columns=columns)
    # 検証
    assert category == ["使い方"]
    assert name == ["a"]


def test_with_metadata_fields() -> None:
    """対応付けた列の型で加える（正常系）。"""
    from project_index.features.search.fields import with_metadata_fields
    from project_index.features.sources.types import DocumentTable

    # 準備
    fields: dict[str, FieldType] = {"name": "string", "section": "string", "labels": "array"}
    row = DocumentTable(
        id="guide",
        paths=["guide/files.yaml"],
        schema_path="schemas/files.schema.yaml",
        metadata={
            "category": "section",
            "kinds": "labels",
            "area": "meta.area",
            "all": "**.section",
            "name": "title",
        },
    )
    row_fields: dict[str, FieldType] = {"section": "string", "labels": "array"}
    # 実行
    result = with_metadata_fields(fields, [(row, row_fields)])
    # 検証
    assert result == {
        "name": "string",
        "section": "string",
        "labels": "array",
        "category": "string",
        "kinds": "array",
        "area": "string",
        "all": "string",
    }
    assert fields == {"name": "string", "section": "string", "labels": "array"}


def test_with_metadata_fields_when_rows_differ() -> None:
    """行ごとに型が食い違うキーと他の行のスキーマ（正常系）。"""
    from project_index.features.search.fields import with_metadata_fields
    from project_index.features.sources.types import DocumentTable

    # 準備
    fields: dict[str, FieldType] = {"section": "number", "labels": "array"}
    row_a = DocumentTable(
        id="guide",
        paths=["guide/files.yaml"],
        schema_path="schemas/guide.schema.yaml",
        metadata={"order": "section"},
    )
    row_b = DocumentTable(
        id="api",
        paths=["api/*.yaml"],
        schema_path="schemas/api.schema.yaml",
        metadata={"order": "labels"},
    )
    # 実行
    result = with_metadata_fields(
        fields,
        [(row_a, {}), (row_b, {"section": "number", "labels": "array"})],
    )
    # 検証
    assert result["order"] == "string"


def test_field_values_when_array_item_keys(make_document: Callable[..., Document]) -> None:
    """配列の中のオブジェクトのキーの値（正常系）。"""
    # 準備
    document = make_document(data={"uses": [{"id": "compare"}, {"id": "list"}, {"name": "x"}]})
    # 実行
    result = field_values(document, "uses[].id")
    # 検証
    assert result == ["compare", "list"]


def test_known_fields_when_array_items() -> None:
    """配列の中のオブジェクトのキー（正常系）。"""
    # 準備
    schema: YamlObject = {
        "type": "object",
        "properties": {
            "uses": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "refs": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"to": {"type": "string"}},
                            },
                        },
                    },
                },
            },
            "category": {"type": "object", "properties": {"id": {"type": "string"}}},
        },
    }
    # 実行
    fields = known_fields([schema])
    # 検証
    assert fields["uses"] == "array"
    assert fields["uses[].id"] == "string"
    assert fields["uses[].refs[].to"] == "string"
    assert fields["category.id"] == "string"
    assert "uses.id" not in fields
    assert "uses.refs.to" not in fields


def test_known_fields_metadata_types() -> None:
    """共通のキーの型（正常系）。"""
    # 準備
    from project_index.features.documents.fields import METADATA_FIELD_TYPES

    schema: YamlObject = {"type": "object"}
    # 実行
    fields = known_fields([schema])
    # 検証
    assert {key: fields[key] for key in METADATA_FIELD_TYPES} == dict(METADATA_FIELD_TYPES)
    assert fields["tags"] == "array"
    assert fields["main_tags"] == "array"
    assert fields["related"] == "array"
    assert fields["aliases"] == "array"
    assert fields["avoid"] == "array"
    assert fields["port"] == "number"


def test_known_fields_when_composition() -> None:
    """allOf・anyOf・oneOf の要素のキー（正常系）。"""
    # 準備
    schema: YamlObject = {
        "type": "object",
        "allOf": [{"properties": {"top": {"type": "string"}}}],
        "properties": {
            "a": {"allOf": [{"type": "object", "properties": {"x": {"type": "string"}}}]},
            "b": {
                "anyOf": [
                    {"type": "object", "properties": {"y": {"type": "number"}}},
                    {"type": "null"},
                ]
            },
            "c": {
                "oneOf": [
                    {"type": "object", "properties": {"z": {"type": "string"}}},
                    {"type": "string"},
                ]
            },
            "d": {
                "anyOf": [
                    {"type": "object", "properties": {"v": {"type": "string"}}},
                    {"type": "object", "properties": {"v": {"type": "number"}}},
                ]
            },
        },
    }
    # 実行
    fields = known_fields([schema])
    # 検証
    assert fields["top"] == "string"
    assert fields["a.x"] == "string"
    assert fields["b.y"] == "number"
    assert fields["c.z"] == "string"
    assert fields["d.v"] == "string"
    assert fields["a"] == "string"
    assert fields["b"] == "string"
    assert fields["c"] == "string"


def test_known_fields_when_merged_ref() -> None:
    """`allOf` の要素の項目が `true` の場合も、最上位の項目の型を維持する（正常系）。"""
    # 準備
    schema: YamlObject = {
        "properties": {"a": {"type": "integer"}},
        "allOf": [{"properties": {"a": True, "b": {"type": "string"}}}],
    }
    # 実行
    fields = known_fields([schema])
    # 検証
    assert fields["a"] == "number"
    assert fields["b"] == "string"


def test_known_fields_when_recursive_ref() -> None:
    """循環して最上位の $defs を指して残った参照（正常系）。"""
    # 準備
    schema: YamlObject = {
        "type": "object",
        "properties": {
            "tree": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": "#/$defs/node"}},
                },
            },
        },
        "$defs": {
            "node": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": "#/$defs/node"}},
                },
            },
        },
    }
    # 実行
    fields = known_fields([schema])
    # 検証
    assert fields["tree.name"] == "string"
    assert fields["tree.children"] == "array"
    assert fields["tree.children[].name"] == "string"
    assert fields["tree.children[].children"] == "array"
    assert "tree.children[].children[].name" not in fields


def test_known_fields_when_unresolvable_ref() -> None:
    """たどらない参照（正常系）。"""
    # 準備
    schema: YamlObject = {
        "type": "object",
        "properties": {
            "x": {"$ref": "other.schema.yaml#/$defs/a"},
            "y": {"$ref": "#/$defs/missing"},
        },
        "$defs": {"present": {"type": "object", "properties": {"p": {"type": "string"}}}},
    }
    # 実行
    fields = known_fields([schema])
    # 検証
    assert fields["x"] == "string"
    assert fields["y"] == "string"
    assert [path for path in fields if path.startswith(("x.", "y."))] == []
