from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ServedSource,
    SourceConfig,
)
from project_index.shared.errors import UnknownKindError

if TYPE_CHECKING:
    from collections.abc import Callable


def test_served_source_table(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """行を引く（正常系）。"""
    # 準備
    documents = [
        DocumentTable(
            id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
        ),
        DocumentTable(id="notes", paths=["docs/note/*.md"], schema_path="schemas/rule.schema.yaml"),
    ]
    source = make_served_source(config=make_source_config(documents=documents))
    # 実行
    result = source.table("notes")
    # 検証
    assert result.id == "notes"


def test_served_source_table_when_unknown(
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """無い種類（異常系）。"""
    # 準備
    documents = [
        DocumentTable(
            id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
        ),
        DocumentTable(
            id="notes",
            paths=["docs/note/*.md"],
            schema_path="schemas/rule.schema.yaml",
            enabled=False,
        ),
    ]
    source = make_served_source(config=make_source_config(documents=documents))
    # 実行・検証
    with pytest.raises(UnknownKindError) as exc_info:
        source.table("x")
    assert exc_info.value.kinds == ["rules"]


def test_document_table_excludes() -> None:
    """ファイル名で当てる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/**/*"],
        schema_path="schemas/rule.schema.yaml",
        exclude=["README.md", "_*.yaml"],
    )
    # 実行
    by_name = table.excludes("docs/a/README.md")
    by_glob = table.excludes("docs/_x.yaml")
    by_folder = table.excludes("docs/README.md/a.md")
    # 検証
    assert by_name is True
    assert by_glob is True
    assert by_folder is False


def test_document_table_excludes_when_path_pattern() -> None:
    """`/` を含む値はパスで当てる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="root",
        paths=["files.yaml"],
        schema_path="schemas/files.schema.yaml",
        exclude=["docs/pr/**", "README.md"],
    )
    # 実行
    under_folder = table.excludes("docs/pr/1/a.md")
    similar_folder = table.excludes("docs/prx/a.md")
    deeper_folder = table.excludes("x/docs/pr/a.md")
    by_name = table.excludes("docs/README.md")
    # 検証
    assert under_folder is True
    assert similar_folder is False
    assert deeper_folder is False
    assert by_name is True


def test_document_table_column() -> None:
    """記載した列名と記載していないキー（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"id": "path"},
    )
    # 実行
    written = table.column("id")
    unwritten = table.column("name")
    # 検証
    assert written == "path"
    assert unwritten == "name"


def test_direct_commit_config_when_object_kinds() -> None:
    """設定のオブジェクトの要素を種類と本文を断る種類に分ける（正常系）。"""
    # 準備
    value = {"branch": "data", "kinds": ["note", {"id": "files", "body": False}, {"id": "memo"}]}
    # 実行
    result = DirectCommitConfig.model_validate(value)
    # 検証
    assert result.kinds == ["note", "files", "memo"]
    assert result.metadata_only_kinds == ["files"]


def test_direct_commit_config_when_attribute_names() -> None:
    """属性の名前の値を受け付ける（正常系）。"""
    # 準備
    value = {"branch": "data", "kinds": ["note", "files"], "metadata_only_kinds": ["files"]}
    # 実行
    result = DirectCommitConfig.model_validate(value)
    # 検証
    assert result.kinds == ["note", "files"]
    assert result.metadata_only_kinds == ["files"]


def test_source_config_when_attribute_names() -> None:
    """設定のキーと属性の名前のどちらでも作る（正常系）。"""
    # 準備
    by_key = {"name": "sample", "related": {"types": ["references"]}}
    by_name = {"name": "sample", "related_types": ["references"]}
    # 実行
    from_key = SourceConfig.model_validate(by_key)
    from_name = SourceConfig.model_validate(by_name)
    # 検証
    assert from_key.related_types == ["references"]
    assert from_name.related_types == ["references"]


def test_document_table_matches() -> None:
    """paths に当たる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="notes", paths=["docs/**/*.md"], schema_path="schemas/rule.schema.yaml", exclude=[]
    )
    # 実行
    result = table.matches("docs/a/b.md")
    # 検証
    assert result is True


def test_document_table_matches_when_excluded() -> None:
    """除外の名前に当たる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="notes",
        paths=["docs/**/*.md"],
        schema_path="schemas/rule.schema.yaml",
        exclude=["README.md"],
    )
    # 実行
    excluded = table.matches("docs/a/README.md")
    kept = table.matches("docs/a/b.md")
    # 検証
    assert excluded is False
    assert kept is True


def test_document_table_matches_when_outside_paths() -> None:
    """paths に当たらない（正常系）。"""
    # 準備
    table = DocumentTable(id="notes", paths=["docs/*.md"], schema_path="schemas/rule.schema.yaml")
    # 実行
    result = table.matches("src/a.md")
    # 検証
    assert result is False


@pytest.mark.parametrize(
    ("config_dir", "expected"),
    [
        pytest.param("content/node-docs/brain", Path("/r/content/node-docs/brain"), id="below"),
        pytest.param(".", Path("/r"), id="same"),
    ],
)
def test_served_source_config_root(
    make_served_source: Callable[..., ServedSource], config_dir: str, expected: Path
) -> None:
    """基準のフォルダの下の設定ファイルのフォルダ（正常系）。"""
    # 準備
    source = make_served_source(root=Path("/r"), config_dir=PurePosixPath(config_dir))
    # 実行
    result = source.config_root
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    ("config_dir", "expected"),
    [
        pytest.param(
            "content/node-docs/brain", "content/node-docs/brain/note.schema.yaml", id="below"
        ),
        pytest.param(".", "note.schema.yaml", id="same"),
    ],
)
def test_served_source_config_path(
    make_served_source: Callable[..., ServedSource], config_dir: str, expected: str
) -> None:
    """設定ファイルのフォルダの下のスキーマ（正常系）。"""
    # 準備
    source = make_served_source(root=Path("/r"), config_dir=PurePosixPath(config_dir))
    # 実行
    result = source.config_path("note.schema.yaml")
    # 検証
    assert result == expected
