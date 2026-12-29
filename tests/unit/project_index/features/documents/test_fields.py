from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import fields as fields_module
from project_index.features.documents.fields import resolve_metadata
from project_index.features.sources.types import DocumentTable

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.types import Document
    from project_index.shared.json_types import YamlObject


def test_resolve_metadata() -> None:
    """列名の対応と同じ名前の列（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"name": "title"},
        alias_type="term",
    )
    data: YamlObject = {"id": "a", "title": "A", "tags": ["x"], "visibility": "internal"}
    # 実行
    result = resolve_metadata(data, table)
    # 検証
    assert result == {
        "id": "a",
        "name": "A",
        "tags": ["x"],
        "alias_type": "term",
        "visibility": "internal",
    }


def test_resolve_metadata_when_nested_field() -> None:
    """入れ子の列（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"description": "meta.summary"},
    )
    data: YamlObject = {"meta": {"summary": "s"}}
    # 実行
    result = resolve_metadata(data, table)
    # 検証
    assert result["description"] == "s"


def test_resolve_metadata_when_any_depth() -> None:
    """最上位と入れ子の関連をまとめる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="nested",
        paths=["nested/*.yaml"],
        schema_path="schemas/nested.schema.yaml",
        metadata={"related": "**.refs[]"},
    )
    n1: YamlObject = {
        "id": "n1",
        "refs": [{"to": "n2", "type": "references"}],
        "functions": [{"refs": [{"to": "n3", "type": "references"}]}],
    }
    n2 = {"id": "n2"}
    # 実行
    results = [resolve_metadata(n1, table), resolve_metadata(n2, table)]
    # 検証
    assert results[0]["related"] == [
        {"to": "n2", "type": "references"},
        {"to": "n3", "type": "references"},
    ]
    assert "related" not in results[1]


def test_resolve_metadata_when_object_array() -> None:
    """オブジェクトの配列のタグ（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"tags": "tags[].name", "main_tags": "tags[main].name"},
    )
    data: YamlObject = {"tags": [{"name": "mcp", "main": True}, {"name": "設計"}]}
    # 実行
    result = resolve_metadata(data, table)
    # 検証
    assert result["tags"] == ["mcp", "設計"]
    assert result["main_tags"] == ["mcp"]


def test_missing_ref_fields() -> None:
    """metadata に書いた列だけを数える（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"name": "title", "description": "summary"},
    )
    data = {"summary": "s"}
    # 実行
    result = fields_module.missing_ref_fields(data, table)
    # 検証
    assert result == [("name", "title")]


def test_missing_ref_fields_when_any_depth() -> None:
    """`**.` で始まる列は、取り出した結果が空でも数えない（正常系）。"""
    # 準備
    table = DocumentTable(
        id="modules",
        paths=["docs/*.yaml"],
        schema_path="schemas/module.schema.yaml",
        metadata={"related": "**.refs[]", "name": "title"},
    )
    data: YamlObject = {"id": "n1", "functions": [{"name": "f"}]}
    # 実行
    result = fields_module.missing_ref_fields(data, table)
    # 検証
    assert result == [("name", "title")]


@pytest.mark.parametrize(
    ("body_path", "expected"),
    [
        pytest.param("docs/a.md", True, id="markdown"),
        pytest.param("docs/B.MD", True, id="upper-case"),
        pytest.param("src/a.py", False, id="source-code"),
        pytest.param(None, False, id="no-body-file"),
    ],
)
def test_is_markdown_body(
    make_document: Callable[..., Document], body_path: str | None, expected: bool
) -> None:
    """本文のファイルの拡張子（正常系）。"""
    # 準備
    from project_index.features.documents.fields import is_markdown_body

    document = make_document(path="docs/x.md", body_path=body_path)
    # 実行
    result = is_markdown_body(document)
    # 検証
    assert result is expected


def test_unresolved_related() -> None:
    """source を持たない関連だけを照合する（正常系）。"""
    # 準備
    metadata: YamlObject = {
        "related": [
            {"to": "src/b.py"},
            {"to": "src/z.py"},
            {"to": "other-doc", "source": "other"},
            {"to": "src/y.py", "source": None},
            {"type": "tests"},
        ]
    }
    ids = {"src/a.py", "src/b.py"}
    # 実行
    result = fields_module.unresolved_related(metadata, ids)
    # 検証
    assert result == ["src/z.py", "src/y.py"]


def test_unresolved_related_when_not_list() -> None:
    """related が配列でない（正常系）。"""
    # 準備
    ids = {"src/a.py"}
    # 実行
    missing = fields_module.unresolved_related({"name": "a"}, ids)
    text = fields_module.unresolved_related({"related": "src/z.py"}, ids)
    # 検証
    assert missing == []
    assert text == []
