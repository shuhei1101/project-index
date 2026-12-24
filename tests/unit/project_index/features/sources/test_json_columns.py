from __future__ import annotations

import copy
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_outside_refs() -> None:
    """宣言内の定義を指す参照は返却しない（正常系）。"""
    from project_index.features.sources.json_columns import outside_refs

    # 準備
    declaration: YamlObject = {
        "properties": {"root": {"$ref": "#/$defs/node"}},
        "items": {"$ref": "#/$defs/a~1b"},
        "$defs": {
            "node": {"properties": {"children": {"items": {"$ref": "#/$defs/node"}}}},
            "a/b": {"type": "string"},
        },
    }
    # 実行
    result = outside_refs(declaration)
    # 検証
    assert result == []


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param("#/$defs/none", id="missing-definition"),
        pytest.param("other.yaml", id="file"),
        pytest.param("other.yaml#/$defs/node", id="definition-in-file"),
        pytest.param("#", id="root"),
        pytest.param("#/properties/x", id="property"),
        pytest.param("#/$defs/node/properties/x", id="inside-definition"),
    ],
)
def test_outside_refs_when_outside(ref: str) -> None:
    """宣言の外を指す参照を返却する（異常系）。"""
    from project_index.features.sources.json_columns import outside_refs

    # 準備
    declaration: YamlObject = {
        "type": "array",
        "items": {"$ref": ref},
        "$defs": {"node": {"properties": {"x": {"type": "string"}}}},
    }
    # 実行
    result = outside_refs(declaration)
    # 検証
    assert result == [ref]


def test_outside_refs_when_property_named_ref() -> None:
    """名前が `$ref` のキーの定義を参照として扱わない（正常系）。"""
    from project_index.features.sources.json_columns import outside_refs

    # 準備
    declaration: YamlObject = {"properties": {"$ref": {"type": "string"}}}
    # 実行
    result = outside_refs(declaration)
    # 検証
    assert result == []


def test_hoist_definitions() -> None:
    """定義の名前と参照を付け替える（正常系）。"""
    from project_index.features.sources.json_columns import hoist_definitions

    # 準備
    declaration: YamlObject = {
        "$ref": "#/$defs/node",
        "$defs": {"node": {"properties": {"children": {"items": {"$ref": "#/$defs/node"}}}}},
    }
    original = copy.deepcopy(declaration)
    # 実行
    body, definitions = hoist_definitions("0.tree", declaration)
    # 検証
    assert body == {"$ref": "#/$defs/0.tree.node"}
    assert definitions == {
        "0.tree.node": {"properties": {"children": {"items": {"$ref": "#/$defs/0.tree.node"}}}}
    }
    assert declaration == original


def test_hoist_definitions_when_no_defs() -> None:
    """定義を持たない宣言（正常系）。"""
    from project_index.features.sources.json_columns import hoist_definitions

    # 準備
    declaration: YamlObject = {"type": "object", "properties": {"count": {"type": "integer"}}}
    # 実行
    body, definitions = hoist_definitions("0.stats", declaration)
    # 検証
    assert body == {"type": "object", "properties": {"count": {"type": "integer"}}}
    assert definitions == {}


def test_hoist_definitions_when_escaped_name() -> None:
    """区切りの文字を含む名前の定義（正常系）。"""
    from project_index.features.sources.json_columns import hoist_definitions

    from project_index.shared.schema_refs import defs_ref_name

    # 準備
    declaration: YamlObject = {"$ref": "#/$defs/a~1b", "$defs": {"a/b": {"type": "string"}}}
    # 実行
    body, definitions = hoist_definitions("0.tree", declaration)
    # 検証
    assert definitions == {"0.tree.a/b": {"type": "string"}}
    assert defs_ref_name(body["$ref"]) == "0.tree.a/b"
