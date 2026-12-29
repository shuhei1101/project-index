from __future__ import annotations

from typing import TYPE_CHECKING, cast

from project_index.features.validation.rules import check_id_format, check_schema
from project_index.features.write.hints import attach_schema_hints
from project_index.shared.errors import Violation
from project_index.shared.schema_merge import merge_ref_siblings

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject

SCHEMA: YamlObject = {
    "type": "object",
    "required": ["name"],
    "properties": {
        "name": {
            "type": "string",
            "title": "名前",
            "description": "文書の名前",
            "examples": ["設定のリファレンス"],
        },
        "count": {"type": "integer"},
        "status": {
            "type": "string",
            "x-rules": ["current か draft にする"],
            "x-bad-examples": ["済"],
        },
    },
}


def test_attach_schema_hints() -> None:
    """違反した項目の説明だけを添える（正常系）。"""
    # 準備
    data: YamlObject = {"count": "3"}
    violations = check_schema(data, SCHEMA, schema_file="schemas/note.schema.yaml")
    # 実行
    result = attach_schema_hints(violations, schema=SCHEMA, data=data)
    # 検証
    assert [(item.path, item.schema) for item in result] == [
        ("$", {"title": "名前", "description": "文書の名前", "examples": ["設定のリファレンス"]}),
        ("count", None),
    ]


def test_attach_schema_hints_when_rules() -> None:
    """`x-rules`・`x-bad-examples` も添える（正常系）。"""
    # 準備
    data: YamlObject = {"name": "a", "status": 1}
    violations = check_schema(data, SCHEMA, schema_file="schemas/note.schema.yaml")
    # 実行
    result = attach_schema_hints(violations, schema=SCHEMA, data=data)
    # 検証
    assert [item.schema for item in result] == [
        {"x-rules": ["current か draft にする"], "x-bad-examples": ["済"]}
    ]


def test_attach_schema_hints_when_unresolvable() -> None:
    """解決できない参照（正常系）。"""
    # 準備
    schema: YamlObject = {"properties": {"a": {"$ref": "missing.schema.yaml#/$defs/x"}}}
    data: YamlObject = {"a": 1}
    violations = [
        Violation(
            path="$",
            rule="スキーマの参照 missing.schema.yaml#/$defs/x を解決できません（schemas/note.schema.yaml）",
        )
    ]
    # 実行
    result = attach_schema_hints(violations, schema=schema, data=data)
    # 検証
    assert [(item.path, item.schema) for item in result] == [("$", None)]


def test_attach_schema_hints_when_not_schema() -> None:
    """スキーマの違反でないものには添えない（正常系）。"""
    # 準備
    data: YamlObject = {"name": "a"}
    violations = [
        *check_id_format("x", "{kind}-{slug}", kind="rule"),
        Violation(path="name", rule="validator-rule"),
    ]
    # 実行
    result = attach_schema_hints(violations, schema=SCHEMA, data=data)
    # 検証
    assert [(item.path, item.schema) for item in result] == [("id", None), ("name", None)]


def test_attach_schema_hints_when_merged_ref() -> None:
    """`$ref` と同じ階層のキーの違反（正常系）。"""
    # 準備
    code = merge_ref_siblings(
        {"type": "string", "pattern": "^[a-z]+$", "description": "共通の説明"},
        {"pattern": "^.{3}$", "description": "同じ階層の説明"},
    )
    schema = cast("YamlObject", {"type": "object", "properties": {"code": code}})
    data: YamlObject = {"code": "ab"}
    violations = check_schema(data, schema, schema_file="schemas/note.schema.yaml")
    # 実行
    result = attach_schema_hints(violations, schema=schema, data=data)
    # 検証
    assert [(item.path, item.schema) for item in result] == [
        ("code", {"description": "同じ階層の説明"})
    ]
