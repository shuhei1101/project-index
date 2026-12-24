from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for

from project_index.shared.schema_check import schema_violations
from project_index.shared.schema_refs import resolve_schema_refs
from tests.conftest import dig

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.shared.json_types import YamlObject


COMMON_SCHEMA = "$defs:\n  markdown:\n    type: string\n    title: Markdown\n"


def test_resolve_schema_refs(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """同じファイルと別のファイルの参照（正常系）。"""
    # 準備
    write_files(tmp_path, {"schemas/共通.schema.yaml": COMMON_SCHEMA})
    schema: YamlObject = {
        "$defs": {"x": {"type": "integer"}},
        "properties": {
            "a": {"$ref": "#/$defs/x"},
            "b": {"$ref": "共通.schema.yaml#/$defs/markdown", "title": "B"},
        },
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "rule.schema.yaml")
    # 検証
    assert dig(result, "properties", "a") == {"type": "integer"}
    assert dig(result, "properties", "b") == {"type": "string", "title": "B"}


def test_resolve_schema_refs_when_cycle(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """循環する参照（正常系）。"""
    # 準備
    schema: YamlObject = {
        "$defs": {
            "node": {
                "type": "object",
                "properties": {"children": {"items": {"$ref": "#/$defs/node"}}},
            }
        },
        "properties": {"root": {"$ref": "#/$defs/node"}},
    }
    # 実行
    with caplog.at_level(logging.WARNING):
        result = resolve_schema_refs(schema, tmp_path / "rule.schema.yaml")
    # 検証
    children = dig(result, "properties", "root", "properties", "children")
    assert dig(children, "items") == {"$ref": "#/$defs/node"}
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_resolve_schema_refs_when_relative_ref_in_defs(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """`$defs` の中の相対パスの参照と循環する参照（正常系）。"""
    # 準備
    write_files(tmp_path, {"schemas/共通.schema.yaml": "$defs:\n  summary:\n    type: string\n"})
    schema: YamlObject = {
        "$defs": {
            "entry": {
                "type": "object",
                "properties": {
                    "summary": {"$ref": "共通.schema.yaml#/$defs/summary"},
                    "children": {"type": "array", "items": {"$ref": "#/$defs/entry"}},
                },
            }
        },
        "properties": {"entries": {"type": "array", "items": {"$ref": "#/$defs/entry"}}},
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "layout.schema.yaml")
    # 検証
    entry = dig(result, "$defs", "entry", "properties")
    assert dig(entry, "summary") == {"type": "string"}
    assert dig(entry, "children", "items") == {"$ref": "#/$defs/entry"}
    assert dig(result, "properties", "entries", "items", "properties", "summary") == {
        "type": "string"
    }
    assert "共通.schema.yaml" not in repr(result)


TREE_SCHEMA = (
    "$defs:\n"
    "  tree:\n"
    "    type: object\n"
    "    properties:\n"
    "      name:\n"
    "        type: string\n"
    "      children:\n"
    "        type: array\n"
    "        items:\n"
    "          $ref: '#/$defs/tree'\n"
)


def test_resolve_schema_refs_when_cycle_in_other_file(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """別のファイルの中で循環する参照（正常系）。"""
    # 準備
    write_files(tmp_path, {"schemas/共通.schema.yaml": TREE_SCHEMA})
    schema: YamlObject = {"properties": {"tree": {"$ref": "共通.schema.yaml#/$defs/tree"}}}
    value = {"tree": {"name": "a", "children": [{"name": "b", "children": [{"name": "c"}]}]}}
    # 実行
    with caplog.at_level(logging.WARNING):
        result = resolve_schema_refs(schema, tmp_path / "schemas" / "rule.schema.yaml")
    # 検証
    # `共通.schema.yaml#/$defs/tree` を JSON Pointer の区切りとしてエスケープし、URL エンコードした名前を指す
    hoisted_ref = {"$ref": "#/$defs/%E5%85%B1%E9%80%9A.schema.yaml%23~1%24defs~1tree"}
    hoisted = dig(result, "$defs", "共通.schema.yaml#/$defs/tree")
    assert dig(hoisted, "properties", "children", "items") == hoisted_ref
    assert dig(result, "properties", "tree", "properties", "children", "items") == hoisted_ref
    assert (
        list(validator_for(result, default=Draft202012Validator)(result).iter_errors(value)) == []
    )
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_resolve_schema_refs_when_cycle_in_other_file_with_same_name(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """別のファイルの中で循環する参照と同じ名前の定義（正常系）。"""
    # 準備
    write_files(tmp_path, {"schemas/共通.schema.yaml": TREE_SCHEMA})
    schema: YamlObject = {
        "$defs": {"tree": {"type": "string"}, "共通.schema.yaml#/$defs/tree": {"type": "integer"}},
        "properties": {"tree": {"$ref": "共通.schema.yaml#/$defs/tree"}},
    }
    value = {"tree": {"name": "a", "children": [{"name": "b", "children": [{"name": "c"}]}]}}
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "rule.schema.yaml")
    # 検証
    hoisted_ref = {"$ref": "#/$defs/%E5%85%B1%E9%80%9A.schema.yaml%23~1%24defs~1tree-2"}
    assert dig(result, "$defs", "tree") == {"type": "string"}
    assert dig(result, "$defs", "共通.schema.yaml#/$defs/tree") == {"type": "integer"}
    hoisted = dig(result, "$defs", "共通.schema.yaml#/$defs/tree-2")
    assert dig(hoisted, "properties", "children", "items") == hoisted_ref
    assert dig(result, "properties", "tree", "properties", "children", "items") == hoisted_ref
    assert (
        list(validator_for(result, default=Draft202012Validator)(result).iter_errors(value)) == []
    )


def test_resolve_schema_refs_when_cycle_back_to_base(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """別のファイルから種類のスキーマへ戻る循環する参照（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "schemas/共通.schema.yaml": (
                "$defs:\n"
                "  wrap:\n"
                "    type: object\n"
                "    properties:\n"
                "      inner:\n"
                "        $ref: 'rule.schema.yaml#/$defs/node'\n"
            )
        },
    )
    schema: YamlObject = {
        "$defs": {
            "node": {
                "type": "object",
                "properties": {"child": {"$ref": "共通.schema.yaml#/$defs/wrap"}},
            }
        },
        "properties": {"root": {"$ref": "#/$defs/node"}},
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "rule.schema.yaml")
    # 検証
    child = dig(result, "$defs", "node", "properties", "child")
    assert dig(child, "properties", "inner") == {"$ref": "#/$defs/node"}
    assert "rule.schema.yaml" not in repr(result)


def test_resolve_schema_refs_when_missing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """参照先が無い（正常系）。"""
    # 準備
    schema: YamlObject = {"properties": {"a": {"$ref": "無い.schema.yaml#/$defs/x"}}}
    # 実行
    with caplog.at_level(logging.WARNING):
        result = resolve_schema_refs(schema, tmp_path / "rule.schema.yaml")
    # 検証
    assert dig(result, "properties", "a") == {"$ref": "無い.schema.yaml#/$defs/x"}
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_resolve_schema_refs_when_read(caplog: pytest.LogCaptureFixture) -> None:
    """読み取りの関数で参照先を読む（正常系）。"""
    # 準備
    files = {"schemas/共通.schema.yaml": "$defs:\n  x:\n    type: integer\n"}
    schema: YamlObject = {
        "properties": {
            "a": {"$ref": "共通.schema.yaml#/$defs/x"},
            "b": {"$ref": "../../out.schema.yaml#/$defs/y"},
        }
    }
    # 実行
    with caplog.at_level(logging.WARNING):
        result = resolve_schema_refs(
            schema, PurePosixPath("schemas/note.schema.yaml"), read=files.get
        )
    # 検証
    assert dig(result, "properties", "a") == {"type": "integer"}
    assert dig(result, "properties", "b") == {"$ref": "../../out.schema.yaml#/$defs/y"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param({"id": "x", "type": "a"}, True, id="valid"),
        pytest.param({"id": "x", "type": "b"}, False, id="sibling_const"),
        pytest.param({"id": "x", "type": "a", "extra": 1}, False, id="unknown_key"),
    ],
)
def test_resolve_schema_refs_when_sibling_keywords(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    *,
    value: YamlObject,
    expected: bool,
) -> None:
    """`$ref` と同じ階層の検査のキー（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "schemas/共通.schema.yaml": (
                "$defs:\n"
                "  effect:\n"
                "    type: object\n"
                "    additionalProperties: false\n"
                "    properties:\n"
                "      id:\n"
                "        type: string\n"
                "      type:\n"
                "        enum: [a, b]\n"
            )
        },
    )
    schema: YamlObject = {
        "$ref": "共通.schema.yaml#/$defs/effect",
        "properties": {"type": {"const": "a"}},
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "asset.schema.yaml")
    # 検証
    assert dig(result, "properties") == {
        "id": {"type": "string"},
        "type": {"enum": ["a", "b"], "const": "a"},
    }
    assert (schema_violations(result, value) == []) is expected


def test_resolve_schema_refs_when_boolean_target(tmp_path: Path) -> None:
    """参照先が真偽値（正常系）。"""
    # 準備
    schema: YamlObject = {
        "$defs": {"any": True, "none": False},
        "properties": {
            "a": {"$ref": "#/$defs/any", "type": "string"},
            "b": {"$ref": "#/$defs/none", "type": "string"},
        },
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "rule.schema.yaml")
    # 検証
    assert dig(result, "properties") == {"a": {"type": "string"}, "b": False}


def test_resolve_schema_refs_when_cycle_with_siblings(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """循環する参照と同じ階層のキーの中の参照（正常系）。"""
    # 準備
    write_files(tmp_path, {"schemas/共通.schema.yaml": "$defs:\n  name:\n    type: string\n"})
    schema: YamlObject = {
        "$defs": {
            "node": {
                "type": "object",
                "properties": {
                    "child": {
                        "$ref": "#/$defs/node",
                        "properties": {"name": {"$ref": "共通.schema.yaml#/$defs/name"}},
                    }
                },
            }
        },
        "properties": {"root": {"$ref": "#/$defs/node"}},
    }
    # 実行
    result = resolve_schema_refs(schema, tmp_path / "schemas" / "rule.schema.yaml")
    # 検証
    assert dig(result, "properties", "root", "properties", "child") == {
        "$ref": "#/$defs/node",
        "properties": {"name": {"type": "string"}},
    }


def test_resolve_schema_refs_when_on_read(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """読み込む参照先のパスを、無いファイルも含めて通知する（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "共通.schema.yaml": "$defs:\n  x:\n    $ref: 別.schema.yaml#/$defs/y\n",
            "別.schema.yaml": "$defs:\n  y: {type: string}\n",
        },
    )
    schema: YamlObject = {
        "properties": {
            "a": {"$ref": "共通.schema.yaml#/$defs/x"},
            "b": {"$ref": "無い.schema.yaml#/$defs/z"},
        }
    }
    notified: set[Path] = set()
    # 実行
    resolve_schema_refs(schema, tmp_path / "rule.schema.yaml", on_read=notified.add)
    # 検証
    root = tmp_path.resolve()
    assert notified == {
        root / "共通.schema.yaml",
        root / "別.schema.yaml",
        root / "無い.schema.yaml",
    }


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("node", id="plain"),
        pytest.param("a/b", id="slash"),
        pytest.param("a~b", id="tilde"),
        pytest.param("日本語", id="japanese"),
        pytest.param("0.tree.node", id="dotted"),
    ],
)
def test_defs_ref_name(name: str) -> None:
    """定義を指す参照から名前を取り出す（正常系）。"""
    from project_index.shared.schema_refs import defs_ref, defs_ref_name

    # 準備
    ref = defs_ref(name)
    # 実行
    result = defs_ref_name(ref)
    # 検証
    assert result == name


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param("#", id="root"),
        pytest.param("#/properties/x", id="property"),
        pytest.param("#/$defs/node/properties/x", id="inside-definition"),
        pytest.param("other.yaml#/$defs/node", id="definition-in-file"),
        pytest.param(1, id="number"),
        pytest.param(None, id="none"),
    ],
)
def test_defs_ref_name_when_not_definition(ref: object) -> None:
    """定義そのものを指さない値（正常系）。"""
    from project_index.shared.schema_refs import defs_ref_name

    # 実行
    result = defs_ref_name(ref)
    # 検証
    assert result is None


@pytest.mark.parametrize(
    ("name", "root_ref", "inner_ref"),
    [
        pytest.param(
            "ノード",
            "#/$defs/%E3%83%8E%E3%83%BC%E3%83%89",
            "#/$defs/%E3%83%8E%E3%83%BC%E3%83%89",
            id="encoded",
        ),
        pytest.param("ノード", "#/$defs/ノード", "#/$defs/%E3%83%8E%E3%83%BC%E3%83%89", id="mixed"),
        pytest.param("a/b", "#/$defs/a~1b", "#/$defs/a~1b", id="slash"),
        pytest.param("a~b", "#/$defs/a~0b", "#/$defs/a~0b", id="tilde"),
    ],
)
def test_resolve_schema_refs_when_cycle_escaped(name: str, root_ref: str, inner_ref: str) -> None:
    """URL エンコード・エスケープした参照の循環（正常系）。"""
    # 準備
    definition: YamlObject = {"properties": {"children": {"items": {"$ref": inner_ref}}}}
    schema: YamlObject = {
        "$defs": {name: definition},
        "properties": {"root": {"$ref": root_ref}},
    }
    # 実行
    result = resolve_schema_refs(schema, PurePosixPath("rule.schema.yaml"), read=lambda _: None)
    # 検証
    assert dig(result, "$defs", name) == definition
    assert dig(result, "properties", "root") == definition
