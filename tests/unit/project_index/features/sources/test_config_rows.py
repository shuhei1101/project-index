from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.search.fields import known_fields
from project_index.features.sources.config_rows import columns_schema
from project_index.features.sources.types import DocumentTable, SqliteColumn, SqliteTable
from project_index.shared.narrowing import as_yaml_object

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_columns_schema() -> None:
    """列の並びと型と説明を写す（正常系）。"""
    # 準備
    table = DocumentTable(
        id="t",
        paths=[],
        schema_path=None,
        sqlite=SqliteTable(
            file="x.db",
            table="t",
            columns=[
                SqliteColumn(name="id", description="ID"),
                SqliteColumn(name="count", type="integer", description="回数"),
                SqliteColumn(name="tags", type="json", description="タグ"),
            ],
        ),
    )
    # 実行
    result = columns_schema(table)
    # 検証
    assert result == {
        "type": "object",
        "properties": {
            "id": {"title": "ID", "type": "string"},
            "count": {"title": "回数", "type": "integer"},
            "tags": {"title": "タグ"},
        },
    }


def _json_table(**declarations: YamlObject | None) -> DocumentTable:
    """列名ごとに宣言を持つ `json` の列を並べた行を返す（`None` は宣言の無い列）。"""
    return DocumentTable.model_validate(
        {
            "id": "t",
            "sqlite": {
                "file": "x.db",
                "table": "t",
                "columns": [
                    {
                        "name": name,
                        "type": "json",
                        "description": f"{name} の説明",
                        **({} if declaration is None else {"json": {"schema": declaration}}),
                    }
                    for name, declaration in declarations.items()
                ],
            },
        }
    )


def test_columns_schema_when_json_schema() -> None:
    """宣言した構造を列のスキーマに含める（正常系）。"""
    # 準備
    table = _json_table(
        stats={
            "type": "object",
            "title": "宣言の題名",
            "properties": {"count": {"type": "integer"}},
        },
        actions={
            "type": "array",
            "items": {"$ref": "#/$defs/action"},
            "$defs": {"action": {"type": "object", "properties": {"kind": {"type": "string"}}}},
        },
        labels=None,
    )
    # 実行
    result = columns_schema(table)
    # 検証
    assert result["properties"] == {
        "stats": {
            "type": "object",
            "title": "stats の説明",
            "properties": {"count": {"type": "integer"}},
        },
        "actions": {
            "type": "array",
            "title": "actions の説明",
            "items": {"type": "object", "properties": {"kind": {"type": "string"}}},
        },
        "labels": {"title": "labels の説明"},
    }


def _tree_declaration(field: str) -> YamlObject:
    """`field` と、自分自身の配列 `children` を持つ定義 `node` を最上位の `$ref` で指す宣言を返す。"""
    return {
        "$ref": "#/$defs/node",
        "$defs": {
            "node": {
                "type": "object",
                "properties": {
                    field: {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": "#/$defs/node"}},
                },
            }
        },
    }


def test_columns_schema_when_same_definition_name() -> None:
    """列ごとの同じ名前の循環する定義（正常系）。"""
    from project_index.features.sources.json_columns import outside_refs

    # 準備
    table = _json_table(tree=_tree_declaration("name"), menu=_tree_declaration("label"))
    # 実行
    result = columns_schema(table)
    fields = known_fields([result])
    # 検証
    assert sorted(as_yaml_object(result["$defs"])) == ["0.tree.node", "1.menu.node"]
    assert outside_refs(result) == []
    assert {"tree.name", "tree.children[].name", "menu.children[].label"} <= set(fields)
    assert {"tree.label", "tree.children[].children[].name"}.isdisjoint(fields)


@pytest.mark.parametrize(
    ("column", "name", "ref", "shown", "hidden"),
    [
        pytest.param(
            "木",
            "node",
            "#/$defs/node",
            "木.children[].name",
            "木.children[].children[].name",
            id="japanese-column",
        ),
        pytest.param(
            "my col",
            "node",
            "#/$defs/node",
            "my col.children[].name",
            "my col.children[].children[].name",
            id="space-in-column",
        ),
        pytest.param(
            "tree",
            "ノード",
            "#/$defs/ノード",
            "tree.children[].name",
            "tree.children[].children[].name",
            id="japanese-definition",
        ),
        pytest.param(
            "tree",
            "a/b",
            "#/$defs/a~1b",
            "tree.children[].name",
            "tree.children[].children[].name",
            id="slash-in-definition",
        ),
    ],
)
def test_columns_schema_when_escaped_name(
    column: str, name: str, ref: str, shown: str, hidden: str
) -> None:
    """URL エンコード・エスケープの対象の文字を含む、列名と定義の名前（正常系）。"""
    # 準備
    declaration: YamlObject = {
        "$ref": ref,
        "$defs": {
            name: {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": ref}},
                },
            }
        },
    }
    table = _json_table(**{column: declaration})
    # 実行
    fields = known_fields([columns_schema(table)])
    # 検証
    assert shown in fields
    assert hidden not in fields
