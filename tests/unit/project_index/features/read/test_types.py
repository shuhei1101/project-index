from __future__ import annotations

from project_index.features.read.types import (
    DocumentCommonKeys,
    DocumentListItem,
    SourceConfigDirectCommit,
    SourceConfigResponse,
    SourceDecisions,
    SourceDiff,
    SourceDocumentRow,
    SourceNav,
)
from project_index.features.sources.types import DocumentTable

NAV_INPUT = {
    "tabs": [
        {
            "title": "t",
            "items": [
                {"page": "p"},
                {"auto": {"group_by": "@folder", "folder_depth": 2}},
                {
                    "group": "g",
                    "auto": {"document": "d", "filter": {"and": [{"field": "k", "op": "exists"}]}},
                },
            ],
        }
    ]
}


def _source_config(nav: SourceNav | None) -> SourceConfigResponse:
    """nav だけを変えた配信元の設定の応答を作る。"""
    return SourceConfigResponse(
        nav=nav,
        documents=[],
        decisions=SourceDecisions(),
        github=None,
        diff=SourceDiff(),
        schemas=None,
        direct_commit=SourceConfigDirectCommit(metadata_only_kinds=[]),
    )


def test_source_config_response_serialize_nav() -> None:
    """配信元の設定に記載したキーだけを返却する（正常系）。"""
    # 準備
    response = _source_config(SourceNav.model_validate(NAV_INPUT))
    # 実行
    dumped = response.model_dump(mode="json")
    # 検証
    assert dumped["nav"] == {
        "tabs": [
            {
                "title": "t",
                "items": [
                    {"page": "p"},
                    {"auto": {"group_by": "@folder", "folder_depth": 2}},
                    {
                        "group": "g",
                        "auto": {
                            "document": "d",
                            "filter": {"and": [{"field": "k", "op": "exists"}]},
                        },
                    },
                ],
            }
        ]
    }


def test_source_config_response_serialize_nav_when_none() -> None:
    """nav が無いときは null にする（正常系）。"""
    # 準備
    response = _source_config(None)
    # 実行
    dumped = response.model_dump(mode="json")
    # 検証
    assert dumped["nav"] is None


def test_document_list_item_serialize_common_keys() -> None:
    """文書に有るキーだけを返却する（正常系）。"""
    # 準備
    item = DocumentListItem(
        id="a",
        path="docs/a.yaml",
        kind="rules",
        name="A",
        common_keys=DocumentCommonKeys.model_validate({"id": "a", "tags": ["x"]}),
    )
    # 実行
    dumped = item.model_dump(mode="json", by_alias=True)
    # 検証
    assert dumped["commonKeys"] == {"id": "a", "tags": ["x"]}


def test_source_document_row_from_domain() -> None:
    """既定値を埋めた行にする（正常系）。"""
    # 準備
    row = DocumentTable(id="rules", paths=["docs/*.yaml"])
    # 実行
    dumped = SourceDocumentRow.from_domain(row).model_dump()
    # 検証
    assert dumped["search"] is True
    assert dumped["metadata"] == {}
    assert dumped["body_file"] is None
    assert dumped["sqlite"] is None
    assert "schema" in dumped
    assert "schema_path" not in dumped
