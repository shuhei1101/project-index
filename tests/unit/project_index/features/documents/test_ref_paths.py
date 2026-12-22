from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import ref_paths as ref_paths_module
from project_index.features.documents.ref_paths import resolve_ref_path
from project_index.shared.errors import InvalidArgumentError
from tests.conftest import dig

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject

_REF_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "functions": {"$ref": "#/$defs/functions"},
        "steps": {"type": "array", "items": {"type": "object"}},
        "notes": {"type": "object", "additionalProperties": {"type": "string"}},
    },
    "$defs": {
        "functions": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "process": {"type": "string"}},
            },
        },
    },
}


def _ref_data() -> YamlObject:
    """参照の型の項目のパスのテストに使う内容を返す。"""
    return {
        "functions": [
            {"name": "load", "process": "x"},
            {"name": "save", "process": "x"},
            {"name": "save", "process": "x"},
        ],
        "steps": [{"name": "a", "body": "x"}],
        "notes": {"main.py の補足": "x"},
    }


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("functions[save].process", ["functions", 1, "process"], id="first"),
        pytest.param("functions[save#2].process", ["functions", 2, "process"], id="second"),
    ],
)
def test_resolve_ref_path(path: str, expected: list[str | int]) -> None:
    """x-key の値と順番で要素を指す（正常系）。"""
    # 準備
    data = _ref_data()
    # 実行
    result = resolve_ref_path(data, _REF_SCHEMA, path)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("functions[save].usecase", ["functions", 1, "usecase"], id="element_key"),
        pytest.param("notes[a.b]", ["notes", "a.b"], id="dict_key"),
    ],
)
def test_resolve_ref_path_when_missing_last(path: str, expected: list[str | int]) -> None:
    """最後の辞書のキーが無くても解く（正常系）。"""
    # 準備
    data = _ref_data()
    # 実行
    result = resolve_ref_path(data, _REF_SCHEMA, path, missing_last=True)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("path", "message"),
    [
        pytest.param("functions[missing]", "name が missing の要素がありません", id="element"),
        pytest.param("functions[save].other.usecase", "にキー other がありません", id="middle"),
    ],
)
def test_resolve_ref_path_when_missing_last_unresolved(path: str, message: str) -> None:
    """最後の辞書のキー以外が無い（異常系）。"""
    # 準備
    data = _ref_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match=message):
        resolve_ref_path(data, _REF_SCHEMA, path, missing_last=True)


def test_resolve_ref_path_when_dict_key() -> None:
    """`.` を含む辞書のキー（正常系）。"""
    # 準備
    data: YamlObject = {"notes": {"main.py の補足": "x"}}
    # 実行
    result = resolve_ref_path(data, _REF_SCHEMA, "notes[main.py の補足]")
    # 検証
    assert result == ["notes", "main.py の補足"]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        pytest.param("steps[a].body", "x-key を持たない配列です", id="no_x_key"),
        pytest.param(
            "functions[missing].process", "name が missing の要素がありません", id="missing"
        ),
        pytest.param("functions[save#3].process", "name が save の要素は 2 個です", id="order"),
        pytest.param("notes[missing]", "キー missing がありません", id="no_key"),
    ],
)
def test_resolve_ref_path_when_unresolved(path: str, message: str) -> None:
    """要素・キーを指せない（異常系）。"""
    # 準備
    data = _ref_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match=message):
        resolve_ref_path(data, _REF_SCHEMA, path)


_NESTED_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "request": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
            },
        },
        "notes": {"type": "object", "additionalProperties": {"type": "string"}},
    },
}


def _nested_data() -> YamlObject:
    """値に `[` `]` を含む参照の型の項目のパスのテストに使う内容を返す。"""
    return {
        "request": [
            {"name": "operations[].fields", "description": "x"},
            {"name": "operations[].fields", "description": "x"},
        ],
        "notes": {"a[b]": "x"},
    }


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(
            "request[operations[].fields].description",
            ["request", 0, "description"],
            id="element",
        ),
        pytest.param(
            "request[operations[].fields#2].description",
            ["request", 1, "description"],
            id="order",
        ),
        pytest.param("notes[a[b]]", ["notes", "a[b]"], id="dict_key"),
    ],
)
def test_resolve_ref_path_when_nested_brackets(path: str, expected: list[str | int]) -> None:
    """対応の取れた `[` `]` を含む値で要素とキーを指す（正常系）。"""
    # 準備
    data = _nested_data()
    # 実行
    result = resolve_ref_path(data, _NESTED_SCHEMA, path)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("request[operations[.description", id="unclosed"),
        pytest.param("request[a]].description", id="extra_close"),
        pytest.param("notes]", id="close_without_open"),
        pytest.param("request[x]y", id="name_after_close"),
    ],
)
def test_resolve_ref_path_when_unbalanced_brackets(path: str) -> None:
    """`[` `]` の対応が取れない（異常系）。"""
    # 準備
    data = _nested_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="記載方法が誤っています"):
        resolve_ref_path(data, _NESTED_SCHEMA, path)


_MODELS_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "models": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "properties": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


def _models_data() -> YamlObject:
    """`x-key` の配列 `models` を持つ内容を返す。"""
    return {
        "models": [
            {"name": "Row", "properties": ["a"]},
            {"name": "Col", "properties": ["b"]},
        ]
    }


_NODE_SCHEMA: YamlObject = {
    "$ref": "#/$defs/node",
    "$defs": {
        "node": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "children": {
                    "type": "array",
                    "x-key": "name",
                    "items": {
                        "$ref": "#/$defs/node",
                        "properties": {
                            "steps": {
                                "type": "array",
                                "x-key": "id",
                                "items": {"type": "object"},
                            }
                        },
                    },
                },
            },
        }
    },
}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("children[a].children[b]", ["children", 1, "children", 0], id="target"),
        pytest.param("children[a].steps[s]", ["children", 1, "steps", 1], id="siblings"),
    ],
)
def test_resolve_ref_path_when_ref_siblings(path: str, expected: list[str | int]) -> None:
    """循環して残った `$ref` と同じ階層のキー（正常系）。"""
    # 準備
    data: YamlObject = {
        "children": [
            {"name": "z"},
            {"name": "a", "children": [{"name": "b"}], "steps": [{"id": "r"}, {"id": "s"}]},
        ]
    }
    # 実行
    result = resolve_ref_path(data, _NODE_SCHEMA, path)
    # 検証
    assert result == expected


_ALL_OF_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "x-key": "name",
            "allOf": [
                {
                    "items": {
                        "type": "object",
                        "properties": {"steps": {"type": "array", "x-key": "id"}},
                    }
                }
            ],
        }
    },
    "allOf": [
        {
            "properties": {
                "steps": {"type": "array", "x-key": "id", "items": {"type": "object"}},
            }
        }
    ],
}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("steps[s].body", ["steps", 1, "body"], id="properties"),
        pytest.param("groups[g].steps[s]", ["groups", 0, "steps", 1], id="items"),
    ],
)
def test_resolve_ref_path_when_all_of(path: str, expected: list[str | int]) -> None:
    """`allOf` の要素の項目（正常系）。"""
    # 準備
    data: YamlObject = {
        "steps": [{"id": "r"}, {"id": "s", "body": "x"}],
        "groups": [{"name": "g", "steps": [{"id": "r"}, {"id": "s"}]}],
    }
    # 実行
    result = resolve_ref_path(data, _ALL_OF_SCHEMA, path)
    # 検証
    assert result == expected


_FLOWS_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "flows": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "summary": {"type": "string"}},
            },
        },
        "models": dig(_MODELS_SCHEMA, "properties", "models"),
    },
}


def test_array_x_key() -> None:
    """x-key を持つ配列（正常系）。"""
    # 準備
    data: YamlObject = {"flows": [{"name": "A"}], **_models_data()}
    # 実行
    flows = ref_paths_module.array_x_key(data, _FLOWS_SCHEMA, "flows")
    ref_path = ref_paths_module.array_x_key(data, _FLOWS_SCHEMA, "#models[Row].properties")
    index_path = ref_paths_module.array_x_key(data, _FLOWS_SCHEMA, "models[0].properties")
    # 検証
    assert flows == "name"
    assert ref_path is None
    assert index_path is None


def test_array_x_key_when_ref() -> None:
    """`$ref` を解決した配列（正常系）。"""
    # 準備
    schema: YamlObject = {
        "type": "object",
        "properties": {"steps": {"$ref": "#/$defs/steps"}},
        "$defs": {
            "steps": {
                "type": "array",
                "x-key": "name",
                "items": {"type": "object", "properties": {"name": {"type": "string"}}},
            }
        },
    }
    data: YamlObject = {"steps": [{"name": "s1"}]}
    # 実行
    result = ref_paths_module.array_x_key(data, schema, "steps")
    # 検証
    assert result == "name"


def test_array_x_key_when_no_schema() -> None:
    """スキーマに無い項目（正常系）。"""
    # 準備
    data: YamlObject = {"flows": [{"name": "A"}]}
    # 実行
    result = ref_paths_module.array_x_key(data, {}, "flows")
    # 検証
    assert result is None


def test_array_x_key_when_all_of() -> None:
    """`allOf` の要素の配列（正常系）。"""
    # 準備
    data: YamlObject = {"steps": [{"id": "s"}]}
    # 実行
    result = ref_paths_module.array_x_key(data, _ALL_OF_SCHEMA, "steps")
    # 検証
    assert result == "id"
