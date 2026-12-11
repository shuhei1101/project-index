from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.read.nav import zero_count_warnings
from project_index.features.read.types import NavAutoCount
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.service import load_source

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.types import Document
    from project_index.features.settings.types import SourceEntry
    from project_index.shared.json_types import YamlObject


MCP_FILTER: YamlObject = {"field": "tags", "op": "eq", "values": ["mcp"]}
NONE_FILTER: YamlObject = {"field": "tags", "op": "eq", "values": ["none"]}
TODAY = date(2026, 10, 31)


def _tagged_documents(make_document: Callable[..., Document]) -> list[Document]:
    """`tags: [mcp]` の文書を rules と notes に 1 件ずつ、タグの無い文書を rules に 1 件作る。"""
    return [
        make_document(
            id="rule-mcp",
            kind="rules",
            path="docs/rule/mcp.yaml",
            data={"tags": ["mcp"]},
            metadata={"tags": ["mcp"]},
        ),
        make_document(id="rule-plain", kind="rules", path="docs/rule/plain.yaml"),
        make_document(
            id="notes/mcp",
            kind="prompts",
            path="prompts/mcp.md",
            data={"tags": ["mcp"]},
            metadata={"tags": ["mcp"]},
        ),
    ]


def test_nav_auto_counts(make_document: Callable[..., Document]) -> None:
    """入れ子の auto を数える（正常系）。"""
    from project_index.features.read.nav import nav_auto_counts
    from project_index.features.search.fields import known_fields

    # 準備
    nav: YamlObject = {
        "tabs": [
            {"title": "mcp", "items": [{"auto": {"filter": MCP_FILTER}}]},
            {
                "title": "設計",
                "items": [{"group": "規約", "items": [{"auto": {"document": "rules"}}]}],
            },
            {"title": "none", "items": [{"auto": {"filter": NONE_FILTER}}]},
        ]
    }
    # 実行
    result = nav_auto_counts(
        nav, _tagged_documents(make_document), fields=known_fields([]), today=TODAY
    )
    # 検証
    assert [(count.path, count.tab, count.count) for count in result] == [
        ("nav.tabs[0].items[0].auto", "mcp", 2),
        ("nav.tabs[1].items[0].items[0].auto", "設計", 2),
        ("nav.tabs[2].items[0].auto", "none", 0),
    ]


def test_check_nav_filters() -> None:
    """知らない項目と無い行（異常系）。"""
    from project_index.features.read.nav import check_nav_filters
    from project_index.features.search.fields import known_fields

    # 準備
    nav: YamlObject = {
        "tabs": [
            {
                "title": "x",
                "items": [{"auto": {"filter": {"field": "nmae", "op": "eq", "values": ["x"]}}}],
            },
            {"title": "y", "items": [{"auto": {"document": "none"}}]},
        ]
    }
    # 実行
    result = check_nav_filters(nav, table_ids=["rules"], fields=known_fields([]))
    # 検証
    assert [item.path for item in result] == [
        "nav.tabs[0].items[0].auto.filter.field",
        "nav.tabs[1].items[0].auto.document",
    ]
    assert "name" in result[0].fix


def test_nav_warnings(
    make_alias_source_dir: Callable[..., Path],
    make_entry: Callable[..., SourceEntry],
    tmp_path: Path,
) -> None:
    """0 件の条件（正常系）。"""
    from project_index.features.read.nav import nav_warnings

    # 準備
    config = make_alias_source_dir(none_nav=True)
    source, _ = load_source(
        make_entry(str(config), source_id="sample"),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert source is not None
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    result = nav_warnings(store, source, today=TODAY)
    # 検証
    assert [item.path for item in result] == ["nav.tabs[1].items[0].auto.filter"]
    assert result[0].rule.startswith("none:")


def test_nav_warnings_when_no_nav(
    make_alias_source_dir: Callable[..., Path],
    make_entry: Callable[..., SourceEntry],
    tmp_path: Path,
) -> None:
    """nav が無い（正常系）。"""
    from project_index.features.read.nav import nav_warnings

    # 準備
    config = make_alias_source_dir()
    source, _ = load_source(
        make_entry(str(config), source_id="sample"),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert source is not None
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    result = nav_warnings(store, source, today=TODAY)
    # 検証
    assert result == []


OWNER_FILTER = {"field": "owner", "op": "eq", "values": ["alice"]}


def test_nav_warnings_when_records_filter(
    make_records_nav_source_dir: Callable[..., Path],
    make_entry: Callable[..., SourceEntry],
    tmp_path: Path,
) -> None:
    """records の行の 1 行の項目の条件を警告しない（正常系）。"""
    from project_index.features.read.nav import nav_warnings

    # 準備
    config = make_records_nav_source_dir("owner", "string", {"a": "alice"}, nav_filter=OWNER_FILTER)
    source, _ = load_source(
        make_entry(str(config), source_id="sample"),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert source is not None
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    result = nav_warnings(store, source, today=TODAY)
    # 検証
    assert result == []


def test_nav_auto_counts_when_metadata_column(make_document: Callable[..., Document]) -> None:
    """行の metadata で対応付けた列で数える（正常系）。"""
    from project_index.features.read.nav import nav_auto_counts

    # 準備
    documents = [
        make_document(id="guide/a", kind="guide", path="guide/a.md", data={"section": "使い方"}),
        make_document(id="guide/b", kind="guide", path="guide/b.md", data={"section": "はじめに"}),
    ]
    nav: YamlObject = {
        "tabs": [
            {
                "title": "使い方",
                "items": [
                    {
                        "auto": {
                            "document": "guide",
                            "filter": {"field": "category", "op": "eq", "values": ["使い方"]},
                        }
                    }
                ],
            }
        ]
    }
    # 実行
    result = nav_auto_counts(
        nav,
        documents,
        fields={"category": "string"},
        today=TODAY,
        columns={"guide": {"category": "section"}},
    )
    # 検証
    assert [count.count for count in result] == [1]


AREA_FILTER = {"field": "area", "op": "eq", "values": ["使い方"]}


def test_nav_warnings_when_metadata_filter(
    make_records_nav_source_dir: Callable[..., Path],
    make_entry: Callable[..., SourceEntry],
    tmp_path: Path,
) -> None:
    """行の metadata で対応付けたキーの条件を警告しない（正常系）。"""
    from project_index.features.read.nav import nav_warnings

    # 準備
    config = make_records_nav_source_dir(
        "section",
        "string",
        {"a": "使い方"},
        nav_filter=AREA_FILTER,
        metadata={"area": "section"},
    )
    source, _ = load_source(
        make_entry(str(config), source_id="sample"),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert source is not None
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    result = nav_warnings(store, source, today=TODAY)
    # 検証
    assert result == []


def test_zero_count_warnings() -> None:
    """0 件だけを警告にする（正常系）。"""
    # 準備
    counts = [
        NavAutoCount(path="nav.tabs[0].items[0].auto", tab="x", filter=NONE_FILTER, count=0),
        NavAutoCount(path="nav.tabs[0].items[1].auto", tab="x", filter=MCP_FILTER, count=2),
    ]
    # 実行
    result = zero_count_warnings(counts)
    # 検証
    assert [(item.path, item.rule) for item in result] == [
        (
            "nav.tabs[0].items[0].auto.filter",
            'x: 条件 {"field": "tags", "op": "eq", "values": ["none"]} に該当する文書がありません',
        )
    ]
