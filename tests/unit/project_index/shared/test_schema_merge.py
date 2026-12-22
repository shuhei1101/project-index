from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, cast

import pytest

from project_index.shared.schema_check import schema_violations
from project_index.shared.schema_merge import (
    find_keyword_schema,
    find_property_schema,
    merge_ref_siblings,
    merge_schemas,
)

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_merge_ref_siblings() -> None:
    """1 つに合わせられるキー（正常系）。"""
    # 準備
    target: dict[object, object] = {
        "title": "共通",
        "additionalProperties": False,
        "required": ["id"],
        "properties": {"id": {"type": "string"}, "type": {"enum": ["a", "b"]}},
    }
    siblings: dict[object, object] = {
        "title": "種類 a",
        "required": ["type"],
        "properties": {"type": {"const": "a"}},
    }
    # 実行
    result = merge_ref_siblings(target, siblings)
    # 検証
    assert result == {
        "title": "種類 a",
        "additionalProperties": False,
        "required": ["id", "type"],
        "properties": {"id": {"type": "string"}, "type": {"enum": ["a", "b"], "const": "a"}},
    }


@pytest.mark.parametrize(
    ("target", "siblings", "expected"),
    [
        pytest.param(
            {"properties": {"a": {"type": "string"}}},
            {"unevaluatedProperties": False},
            {"properties": {"a": {"type": "string"}}, "unevaluatedProperties": False},
            id="siblings",
        ),
        pytest.param(
            {
                "properties": {"a": {"type": "string"}},
                "unevaluatedProperties": False,
                "x-key": "name",
            },
            {"properties": {"b": {"type": "string"}}},
            {
                "x-key": "name",
                "properties": {"b": {"type": "string"}},
                "allOf": [
                    {
                        "x-key": "name",
                        "properties": {"a": {"type": "string"}},
                        "unevaluatedProperties": False,
                    }
                ],
            },
            id="target",
        ),
    ],
)
def test_merge_ref_siblings_when_unevaluated(
    target: dict[object, object], siblings: dict[object, object], expected: dict[object, object]
) -> None:
    """`unevaluatedProperties` を持つ（正常系）。"""
    # 実行
    result = merge_ref_siblings(target, siblings)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(True, {"type": "string"}, id="true"),
        pytest.param(False, False, id="false"),
    ],
)
def test_merge_ref_siblings_when_boolean(*, target: bool, expected: object) -> None:
    """参照先が真偽値（正常系）。"""
    # 準備
    siblings: dict[object, object] = {"type": "string"}
    # 実行
    result = merge_ref_siblings(target, siblings)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("target", "siblings", "value", "expected"),
    [
        pytest.param(
            {"properties": {"a": {}}, "additionalProperties": False},
            {"properties": {"b": {"type": "string"}}},
            {"a": 1},
            True,
            id="additional_in_target_valid",
        ),
        pytest.param(
            {"properties": {"a": {}}, "additionalProperties": False},
            {"properties": {"b": {"type": "string"}}},
            {"a": 1, "b": "x"},
            False,
            id="additional_in_target_invalid",
        ),
        pytest.param(
            {"properties": {"a": {"type": "string"}}},
            {"properties": {"b": {}}, "additionalProperties": {"type": "integer"}},
            {"b": "x", "c": 1},
            True,
            id="additional_in_siblings_valid",
        ),
        pytest.param(
            {"properties": {"a": {"type": "string"}}},
            {"properties": {"b": {}}, "additionalProperties": {"type": "integer"}},
            {"a": "x"},
            False,
            id="additional_in_siblings_invalid",
        ),
        pytest.param(
            {"patternProperties": {"^x": {"type": "integer"}}},
            {"properties": {"xa": {}}, "additionalProperties": False},
            {"xa": 1},
            True,
            id="pattern_properties_valid",
        ),
        pytest.param(
            {"patternProperties": {"^x": {"type": "integer"}}},
            {"properties": {"xa": {}}, "additionalProperties": False},
            {"xb": 1},
            False,
            id="pattern_properties_invalid",
        ),
        pytest.param(
            {"prefixItems": [{"type": "string"}]},
            {"items": {"type": "integer"}},
            [],
            True,
            id="prefix_items_valid",
        ),
        pytest.param(
            {"prefixItems": [{"type": "string"}]},
            {"items": {"type": "integer"}},
            ["a", 1],
            False,
            id="prefix_items_invalid",
        ),
        pytest.param(
            {"contains": {"type": "string"}},
            {"minContains": 0},
            ["a"],
            True,
            id="contains_valid",
        ),
        pytest.param(
            {"contains": {"type": "string"}},
            {"minContains": 0},
            [1],
            False,
            id="contains_invalid",
        ),
        pytest.param(
            {"if": {"type": "string"}},
            {"then": {"minLength": 3}},
            "a",
            True,
            id="if_then_split_valid",
        ),
        pytest.param(
            {"if": {"type": "string"}, "then": {"minLength": 2}},
            {"if": {"type": "string"}, "then": {"maxLength": 3}},
            "abcd",
            False,
            id="if_then_both_invalid",
        ),
        pytest.param({"pattern": "a"}, {"pattern": "b"}, "ab", True, id="pattern_valid"),
        pytest.param({"pattern": "a"}, {"pattern": "b"}, "a", False, id="pattern_invalid"),
        pytest.param(
            {"type": ["string", "integer"]},
            {"type": ["integer", "null"]},
            1,
            True,
            id="type_valid",
        ),
        pytest.param(
            {"type": ["string", "integer"]},
            {"type": ["integer", "null"]},
            "a",
            False,
            id="type_invalid",
        ),
        pytest.param(
            {"required": ["a"]}, {"required": ["b"]}, {"a": 1, "b": 1}, True, id="required_valid"
        ),
        pytest.param(
            {"required": ["a"]}, {"required": ["b"]}, {"a": 1}, False, id="required_invalid"
        ),
        pytest.param(
            {"allOf": [{"minimum": 2}]}, {"allOf": [{"maximum": 4}]}, 3, True, id="all_of_valid"
        ),
        pytest.param(
            {"allOf": [{"minimum": 2}]}, {"allOf": [{"maximum": 4}]}, 5, False, id="all_of_invalid"
        ),
        pytest.param(
            {"properties": {"a": {}}},
            {"unevaluatedProperties": False},
            {"a": 1},
            True,
            id="unevaluated_properties_in_siblings_valid",
        ),
        pytest.param(
            {"properties": {"a": {}}},
            {"unevaluatedProperties": False},
            {"b": 1},
            False,
            id="unevaluated_properties_in_siblings_invalid",
        ),
        pytest.param(
            {"properties": {"a": {}}, "unevaluatedProperties": False},
            {"properties": {"b": {}}},
            {"a": 1},
            True,
            id="unevaluated_properties_in_target_valid",
        ),
        pytest.param(
            {"properties": {"a": {}}, "unevaluatedProperties": False},
            {"properties": {"b": {}}},
            {"a": 1, "b": 1},
            False,
            id="unevaluated_properties_in_target_invalid",
        ),
        pytest.param(
            {"properties": {"o": {"properties": {"a": {}}}}},
            {"properties": {"o": {"unevaluatedProperties": False}}},
            {"o": {}},
            True,
            id="unevaluated_properties_nested_valid",
        ),
        pytest.param(
            {"properties": {"o": {"properties": {"a": {}}}}},
            {"properties": {"o": {"unevaluatedProperties": False}}},
            {"o": {"a": 1}},
            False,
            id="unevaluated_properties_nested_invalid",
        ),
        pytest.param(
            {"prefixItems": [{"type": "string"}]},
            {"unevaluatedItems": False},
            ["a"],
            True,
            id="unevaluated_items_in_siblings_valid",
        ),
        pytest.param(
            {"prefixItems": [True], "unevaluatedItems": False},
            {"prefixItems": [True, True]},
            [1, 2],
            False,
            id="unevaluated_items_in_target_invalid",
        ),
        pytest.param(
            {"properties": {"o": {"prefixItems": [True]}}},
            {"properties": {"o": {"unevaluatedItems": False}}},
            {"o": [1]},
            False,
            id="unevaluated_items_nested_invalid",
        ),
    ],
)
def test_merge_ref_siblings_matches_specification(
    *, target: dict[str, object], siblings: dict[object, object], value: object, expected: bool
) -> None:
    """合否が仕様と一致する（正常系）。"""
    # 準備
    source = cast("YamlObject", {"$defs": {"x": target}, "$ref": "#/$defs/x", **siblings})
    # 実行
    result = cast("YamlObject", merge_ref_siblings(target, siblings))
    # 検証
    assert (schema_violations(source, value) == []) is expected
    assert (schema_violations(result, value) == []) is expected


def test_merge_schemas_when_conflict() -> None:
    """合わせられないキー（正常系）。"""
    # 準備
    target = {"type": "string", "pattern": "a", "title": "A"}
    other = {"type": "string", "pattern": "b", "title": "B"}
    # 実行
    result = merge_schemas(target, other)
    # 検証
    assert result == {
        "title": "B",
        "type": "string",
        "pattern": "a",
        "allOf": [{"title": "B", "pattern": "b"}],
    }


def test_merge_schemas_when_additional_properties() -> None:
    """`additionalProperties` を持つ側に無い項目（正常系）。"""
    # 準備
    target = {"additionalProperties": False, "properties": {"a": {"type": "integer"}}}
    other = {
        "properties": {"a": {"minimum": 1}, "b": {"type": "string"}},
        "required": ["a", "b"],
    }
    # 実行
    result = merge_schemas(target, other)
    # 検証
    assert result == {
        "additionalProperties": False,
        "properties": {"a": {"type": "integer", "minimum": 1}},
        "required": ["a"],
        "allOf": [{"properties": {"a": True, "b": {"type": "string"}}, "required": ["b"]}],
    }


def test_merge_schemas_when_unevaluated() -> None:
    """`unevaluatedItems` を持つ（正常系）。"""
    # 準備
    target = {"contains": {"type": "string"}}
    other = {"unevaluatedItems": False}
    # 実行
    result = merge_schemas(target, other)
    # 検証
    assert result == {"allOf": [{"contains": {"type": "string"}}, {"unevaluatedItems": False}]}


def test_merge_schemas_when_type_differs() -> None:
    """Python の比較で等しく型の異なる値（正常系）。"""
    # 準備
    target = {"const": 1}
    other = {"const": True}
    # 実行
    result = merge_schemas(target, other)
    # 検証
    assert repr(result) == repr({"const": 1, "allOf": [{"const": True}]})


def test_merge_schemas_when_input_kept() -> None:
    """引数を変えない（正常系）。"""
    # 準備
    target = {
        "properties": {"a": {"type": "object", "properties": {"x": {"type": "string"}}}},
        "allOf": [{"required": ["a"]}],
    }
    other = {
        "properties": {"a": {"properties": {"x": {"pattern": "b"}, "y": {}}}},
        "allOf": [{"required": ["b"]}],
    }
    target_before = deepcopy(target)
    other_before = deepcopy(other)
    # 実行
    merge_schemas(target, other)
    # 検証
    assert target == target_before
    assert other == other_before


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        pytest.param("a", {"type": "string", "title": "A"}, id="both"),
        pytest.param("b", {"type": "array"}, id="all_of"),
        pytest.param("c", None, id="missing"),
    ],
)
def test_find_property_schema(key: str, expected: object) -> None:
    """`properties` と `allOf` の項目（正常系）。"""
    # 準備
    schema: dict[object, object] = {
        "properties": {"a": {"title": "A"}},
        "allOf": [{"properties": {"a": {"type": "string", "title": "X"}, "b": {"type": "array"}}}],
    }
    # 実行
    result = find_property_schema(schema, key)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        pytest.param(
            {"type": "array", "allOf": [{"items": {"type": "object"}}]},
            {"type": "object"},
            id="all_of",
        ),
        pytest.param({"type": "array"}, None, id="missing"),
    ],
)
def test_find_keyword_schema(schema: dict[object, object], expected: object) -> None:
    """最上位と `allOf` の `items`（正常系）。"""
    # 実行
    result = find_keyword_schema(schema, "items")
    # 検証
    assert result == expected
