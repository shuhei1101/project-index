from typing import TYPE_CHECKING

import pytest

from project_index.shared.narrowing import as_yaml_list
from tests.conftest import dig, load_yaml
from tests.unit.project_index.features.admin.conftest import RULE_SCHEMA, admin_handlers

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.settings.types import (
        SourceEntry,
        TerminalConfig,
    )

NAV_CONFIG = (
    "name: navs\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "# 画面の構成\n"
    "nav:\n"
    "  tabs:\n"
    "    - title: 設計\n"
    "      items:\n"
    "        - group: MCP\n"
    "          items:\n"
    "            - page: rules/doc-1\n"
)
INDENTLESS_NAV_CONFIG = (
    "name: navs\n"
    "documents:\n"
    "- id: rules\n"
    "  paths:\n"
    "  - docs/rule/*.yaml\n"
    "  schema: schemas/rule.schema.yaml\n"
    "nav:\n"
    "  tabs:\n"
    "  - title: 設計\n"
    "    items:\n"
    "    - page: rules/doc-1\n"
)
ADDED_MCP_TAB = (
    "  - title: mcp\n"
    "    items:\n"
    "    - auto:\n"
    "        filter:\n"
    "          field: tags\n"
    "          op: eq\n"
    "          values:\n"
    "          - mcp\n"
)


@pytest.fixture
def nav_source(tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]) -> Path:
    """`nav` にタブ `設計`（group `MCP`）を持つ配信元のフォルダを作り、そのフォルダを返す。"""
    root = tmp_path / "navs"
    write_files(
        root,
        {
            "project-index.yaml": NAV_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\ntags: [mcp]\n",
            "docs/rule/doc-2.yaml": "id: doc-2\nname: 文書 2\ntags: [設計]\n",
        },
    )
    return root


def test_write_nav(nav_source: Path, make_terminal_config: Callable[..., TerminalConfig]) -> None:
    """タブを足して group を直す（正常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav

    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(nav_source),
        operations=[
            NavOperation(
                op="add",
                tab="mcp",
                value={
                    "title": "mcp",
                    "items": [
                        {"auto": {"filter": {"field": "tags", "op": "eq", "values": ["mcp"]}}}
                    ],
                },
            ),
            NavOperation(op="update", tab="設計", item="MCP", value={"title": "MCP のツール"}),
        ],
    )
    # 実行
    result = write_nav(request, handlers=handlers)
    # 検証
    text = (nav_source / "project-index.yaml").read_text(encoding="utf-8")
    written = load_yaml(text)
    assert [dig(tab, "title") for tab in as_yaml_list(dig(written, "nav", "tabs"))] == [
        "設計",
        "mcp",
    ]
    assert dig(written, "nav", "tabs", 0, "items", 0, "title") == "MCP のツール"
    assert text.startswith(NAV_CONFIG.split("nav:\n")[0])
    assert [(count.tab, count.count) for count in result.counts] == [("mcp", 1)]
    assert result.warnings == []


def test_write_nav_when_path_not_absolute(
    nav_source: Path,
    make_terminal_config: Callable[..., TerminalConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """絶対パスでない path は、サーバーの作業場所の設定を書き換えない（異常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav
    from project_index.shared.errors import InvalidArgumentError

    # 準備
    handlers = admin_handlers(make_terminal_config)
    monkeypatch.chdir(nav_source)
    request = WriteNavRequest(
        path=".",
        operations=[NavOperation(op="add", tab="mcp", value={"title": "mcp", "items": []})],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        write_nav(request, handlers=handlers)
    assert [item.path for item in exc_info.value.violations] == ["path"]
    assert (nav_source / "project-index.yaml").read_text(encoding="utf-8") == NAV_CONFIG


def test_write_nav_when_zero_count(
    nav_source: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """0 件の条件も書いて警告する（正常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav

    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(nav_source),
        operations=[
            NavOperation(
                op="add",
                tab="none",
                value={
                    "title": "none",
                    "items": [
                        {"auto": {"filter": {"field": "tags", "op": "eq", "values": ["none"]}}}
                    ],
                },
            )
        ],
    )
    # 実行
    result = write_nav(request, handlers=handlers)
    # 検証
    written = load_yaml((nav_source / "project-index.yaml").read_text(encoding="utf-8"))
    assert [dig(tab, "title") for tab in as_yaml_list(dig(written, "nav", "tabs"))] == [
        "設計",
        "none",
    ]
    assert len(result.warnings) == 1
    assert result.warnings[0].path == "nav.tabs[1].items[0].auto.filter"
    assert result.warnings[0].rule.startswith("none:")


def test_write_nav_when_records_filter(
    make_records_nav_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """records の行の 1 行の項目の条件を書ける（正常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav

    # 準備
    config = make_records_nav_source_dir("owner", "string", {"a": "alice"})
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(config.parent),
        operations=[
            NavOperation(
                op="add",
                tab="files",
                value={
                    "title": "files",
                    "items": [
                        {
                            "auto": {
                                "document": "notes",
                                "filter": {"field": "owner", "op": "eq", "values": ["alice"]},
                            }
                        }
                    ],
                },
            )
        ],
    )
    # 実行
    result = write_nav(request, handlers=handlers)
    # 検証
    assert [(count.tab, count.count) for count in result.counts] == [("files", 1)]
    assert result.warnings == []


def test_write_nav_when_metadata_filter(
    make_records_nav_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """行の metadata で対応付けたキーの条件（正常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav

    # 準備
    config = make_records_nav_source_dir(
        "section", "string", {"a": "使い方"}, metadata={"area": "section"}
    )
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(config.parent),
        operations=[
            NavOperation(
                op="add",
                tab="files",
                value={
                    "title": "files",
                    "items": [
                        {
                            "auto": {
                                "document": "notes",
                                "filter": {"field": "area", "op": "eq", "values": ["使い方"]},
                            }
                        }
                    ],
                },
            )
        ],
    )
    # 実行
    result = write_nav(request, handlers=handlers)
    # 検証
    assert [(count.tab, count.count) for count in result.counts] == [("files", 1)]
    assert result.warnings == []


def test_write_nav_when_invalid_filter(
    nav_source: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """使えない条件（異常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav
    from project_index.shared.errors import NavInvalidError

    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(nav_source),
        operations=[
            NavOperation(
                op="add",
                tab="x",
                value={
                    "title": "x",
                    "items": [{"auto": {"filter": {"field": "nmae", "op": "eq", "values": ["x"]}}}],
                },
            )
        ],
    )
    # 実行・検証
    with pytest.raises(NavInvalidError, match="画面の構成が正しくありません") as caught:
        write_nav(request, handlers=handlers)
    assert [item.path for item in caught.value.violations] == [
        "nav.tabs[1].items[0].auto.filter.field"
    ]
    assert (nav_source / "project-index.yaml").read_text(encoding="utf-8") == NAV_CONFIG


def test_write_nav_when_missing_tab(
    nav_source: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """無いタブ（異常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav
    from project_index.shared.errors import InvalidArgumentError

    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(nav_source), operations=[NavOperation(op="remove", tab="none")]
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as caught:
        write_nav(request, handlers=handlers)
    assert caught.value.violations[0].path == "operations[0]"
    assert "設計" in caught.value.violations[0].fix


def test_write_nav_when_overlaid_nav(
    nav_source: Path,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """重ねた設定が nav を持つ（異常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav
    from project_index.shared.errors import InvalidArgumentError

    # 準備
    local = nav_source / "local.yaml"
    local.write_text("nav:\n  tabs: []\n", encoding="utf-8")
    entry = make_entry([str(nav_source / "project-index.yaml"), str(local)], source_id="navs")
    handlers = admin_handlers(make_terminal_config, entry)
    request = WriteNavRequest(
        path=str(nav_source),
        operations=[NavOperation(op="update", tab="設計", value={"title": "設計書"})],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません"):
        write_nav(request, handlers=handlers)


def test_write_nav_when_indent_preserved(
    nav_source: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """設定のファイルの配列の字下げを保つ（正常系）。"""
    from project_index.features.admin.types import NavOperation, WriteNavRequest
    from project_index.features.admin.write_nav import write_nav

    # 準備
    (nav_source / "project-index.yaml").write_text(INDENTLESS_NAV_CONFIG, encoding="utf-8")
    handlers = admin_handlers(make_terminal_config)
    request = WriteNavRequest(
        path=str(nav_source),
        operations=[
            NavOperation(
                op="add",
                tab="mcp",
                value={
                    "title": "mcp",
                    "items": [
                        {"auto": {"filter": {"field": "tags", "op": "eq", "values": ["mcp"]}}}
                    ],
                },
            )
        ],
    )
    # 実行
    write_nav(request, handlers=handlers)
    # 検証
    assert (nav_source / "project-index.yaml").read_text(encoding="utf-8") == (
        INDENTLESS_NAV_CONFIG + ADDED_MCP_TAB
    )
