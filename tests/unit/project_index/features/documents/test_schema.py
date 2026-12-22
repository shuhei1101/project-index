from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import schema as schema_module
from project_index.features.documents.schema import startup_schema
from project_index.features.sources.schema_ref import SchemaRef
from project_index.features.sources.types import DocumentTable, ServedSource, SourceConfig
from project_index.shared.narrowing import as_yaml_object
from tests.conftest import dig, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.shared.json_types import YamlObject


FILES_SCHEMA_TEMPLATE = Path(__file__).parents[5] / "templates" / "files.schema.yaml"

COMMON_SCHEMA = "$defs:\n  markdown:\n    type: string\n    title: Markdown\n"


def test_startup_schema(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """相対パスとほかの配信元の参照（正常系）。"""
    # 準備
    write_files(tmp_path / "sample", {"schemas/共通.schema.yaml": COMMON_SCHEMA})
    local = DocumentTable(id="local", paths=["a/*.yaml"], schema_path="schemas/rule.schema.yaml")
    remote = DocumentTable(
        id="remote",
        paths=["b/*.yaml"],
        schema_path=SchemaRef(source="schemas", path="schemas/note.schema.yaml", ref="v1"),
    )
    source = make_served_source(
        config=SourceConfig(name="sample", documents=[local, remote]),
        schemas={
            "local": {"properties": {"body": {"$ref": "共通.schema.yaml#/$defs/markdown"}}},
            "remote": {"properties": {"body": {"$ref": "keep.schema.yaml#/$defs/x"}}},
        },
    )
    # 実行
    resolved_local = startup_schema(source, local)
    resolved_remote = startup_schema(source, remote)
    # 検証
    assert resolved_local == {"properties": {"body": {"type": "string", "title": "Markdown"}}}
    assert resolved_remote == {"properties": {"body": {"$ref": "keep.schema.yaml#/$defs/x"}}}


def test_records_item_schema() -> None:
    """要素のスキーマを取り出す（正常系）。"""
    # 準備
    schema = load_yaml(FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"))
    # 実行
    result = schema_module.records_item_schema(schema, "files")
    # 検証
    assert result is not None
    assert result["required"] == ["path"]
    assert {"id", "aliases", "inject_when", "category"} <= as_yaml_object(
        dig(result, "properties")
    ).keys()


@pytest.mark.parametrize(
    ("schema", "records"),
    [
        pytest.param({"properties": {"files": {"type": "array"}}}, "files", id="no_items"),
        pytest.param({"type": "object"}, "files", id="no_properties"),
        pytest.param(
            {"properties": {"files": {"type": "array", "items": {"type": "object"}}}},
            "rows",
            id="other_records",
        ),
    ],
)
def test_records_item_schema_when_missing(schema: YamlObject, records: str) -> None:
    """要素のスキーマが無い（正常系）。"""
    # 実行
    result = schema_module.records_item_schema(schema, records)
    # 検証
    assert result is None


def test_records_item_schema_when_all_of() -> None:
    """`allOf` の要素にある要素のスキーマ（正常系）。"""
    # 準備
    schema: YamlObject = {
        "allOf": [
            {
                "properties": {
                    "files": {"type": "array", "items": {"type": "object", "required": ["path"]}}
                }
            }
        ]
    }
    # 実行
    result = schema_module.records_item_schema(schema, "files")
    # 検証
    assert result == {"type": "object", "required": ["path"]}
