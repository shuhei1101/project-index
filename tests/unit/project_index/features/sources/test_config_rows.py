from __future__ import annotations

from project_index.features.sources.config_rows import columns_schema
from project_index.features.sources.types import DocumentTable, SqliteColumn, SqliteTable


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
