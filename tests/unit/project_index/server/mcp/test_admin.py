from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from project_index.features.admin.types import CheckProjectRequest, CheckProjectResult
from project_index.features.lifecycle.control import RestartControl
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.registry import SourceRegistry
from project_index.server.mcp import admin as admin_module
from project_index.server.mcp.admin import ADMIN_TOOLS, build_admin_mcp
from project_index.server.mcp.result import tool_prompt_id

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest
    import uvicorn

    from project_index.features.prompt_doc.runtime import PromptSet
    from project_index.server.deps import Handlers


def test_build_admin_mcp(make_mcp_handlers: Callable[..., Handlers]) -> None:
    """ツールと注釈（正常系）。"""
    # 準備
    mcp = build_admin_mcp(make_mcp_handlers())
    # 実行
    tools = asyncio.run(mcp.list_tools())
    # 検証
    by_name = {tool.name: tool for tool in tools}
    assert [tool.name for tool in tools] == [row.name for row in ADMIN_TOOLS]
    assert {
        name: by_name[name].annotations.destructive_hint  # pyright: ignore[reportOptionalMemberAccess]
        for name in ("restart", "update")
    } == {"restart": True, "update": True}
    assert {
        name: by_name[name].annotations.read_only_hint  # pyright: ignore[reportOptionalMemberAccess]
        for name in ("status", "check_project", "try_convert")
    } == {"status": True, "check_project": True, "try_convert": True}
    assert by_name["write_nav"].annotations is not None
    assert by_name["write_nav"].annotations.destructive_hint is False


def test_build_admin_mcp_when_call(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch
) -> None:
    """サービスへの受け渡し（正常系）。"""
    # 準備
    received: list[CheckProjectRequest] = []

    def fake_check_project(request: CheckProjectRequest, **kwargs: object) -> CheckProjectResult:
        received.append(request)
        return CheckProjectResult(
            path="/tmp/a",
            registered_id=None,
            config_version=None,
            version_state=None,
            violations=[],
            missing_paths=[],
            script_errors=[],
            sync=None,
        )

    monkeypatch.setattr(admin_module, "check_project", fake_check_project)
    mcp = build_admin_mcp(make_mcp_handlers())
    # 実行
    result = asyncio.run(mcp.call_tool("check_project", {"path": "/tmp/a", "format": "json"}))
    # 検証
    assert isinstance(result, CallToolResult)
    assert received[0].path == "/tmp/a"
    assert result.is_error is False
    assert result.structured_content is not None


def test_build_admin_mcp_when_restart_in_progress(
    make_mcp_handlers: Callable[..., Handlers],
) -> None:
    """再起動の途中をエラーにする（正常系）。"""
    # 準備
    control = RestartControl()
    control.attach(cast("uvicorn.Server", SimpleNamespace(should_exit=False)))
    mcp = build_admin_mcp(make_mcp_handlers(restart=control))
    # 実行
    first = asyncio.run(mcp.call_tool("restart", {}))
    second = asyncio.run(mcp.call_tool("restart", {}))
    # 検証
    assert isinstance(first, CallToolResult)
    assert isinstance(second, CallToolResult)
    assert first.structured_content is not None
    assert first.structured_content["restarting"] is True
    assert second.is_error is True
    assert isinstance(second.content[0], TextContent)
    assert second.content[0].text.startswith("RestartInProgressError")


def test_build_admin_mcp_when_descriptions(
    make_mcp_handlers: Callable[..., Handlers], bundled_prompts: PromptSet
) -> None:
    """ツールの説明をプロンプトの YAML から描画する（正常系）。"""
    from mcp import Client

    # 準備
    mcp = build_admin_mcp(make_mcp_handlers())

    async def _initialize() -> str | None:
        async with Client(mcp) as client:
            return client.instructions

    # 実行
    tools = asyncio.run(mcp.list_tools())
    instructions = asyncio.run(_initialize())
    # 検証
    assert {tool.name: tool.description for tool in tools} == {
        name: bundled_prompts.render(tool_prompt_id("project-index-admin", name))
        for name in [row.name for row in ADMIN_TOOLS]
    }
    assert instructions is None


def test_admin_tool_register(make_mcp_handlers: Callable[..., Handlers]) -> None:
    """1 行の登録（正常系）。"""
    # 準備
    row = ADMIN_TOOLS[0]
    mcp = MCPServer("test")
    # 実行
    row.register(mcp, make_mcp_handlers())
    tools = asyncio.run(mcp.list_tools())
    # 検証
    assert [tool.name for tool in tools] == [row.name]
    assert tools[0].annotations == row.annotations


def test_admin_tool_register_when_loading_timeout(
    make_mcp_handlers: Callable[..., Handlers], set_timeouts: Callable[..., None]
) -> None:
    """配信元の読み込みが上限までに終わらなければ、読み込み中のエラーを返却する（異常系）。"""
    # 準備
    set_timeouts(admin_mcp_source_load_sec=1)
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    mcp = build_admin_mcp(make_mcp_handlers(registry=registry))
    started = time.monotonic()
    # 実行
    result = asyncio.run(mcp.call_tool("check_project", {"path": "/tmp/a"}))
    # 検証
    assert time.monotonic() - started < 3
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert "SourceLoadingError" in result.content[0].text
    assert "timeouts.admin_mcp_source_load_sec" in result.content[0].text
