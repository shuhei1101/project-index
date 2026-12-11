from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mcp.server.mcpserver import MCPServer

from project_index.features.write.types import WriteResult
from project_index.server.mcp.docs_tools import DOCS_TOOLS, _recheck_after  # pyright: ignore[reportPrivateUsage]

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers
    from tests.unit.project_index.conftest import FakeRegistry


class _RecordingChecks:
    """`refresh_later` に渡った配信元の ID を記録する、配信元の検査のキャッシュの偽物。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def refresh_later(self, store: object, sources: list[ServedSource]) -> list[object]:
        self.calls.append([source.id for source in sources])
        return []


def test_recheck_after(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """適用したときは書き込める配信元を検査し直す（正常系）。"""
    # 準備
    work = tmp_path / "work"
    sample = make_served_source(
        id="sample", root=tmp_path / "sample", scope_write=[str(work)], scope_read=[]
    )
    other = make_served_source(
        id="other", root=tmp_path / "other", scope_write=[], scope_read=[str(work)]
    )
    checks = _RecordingChecks()
    handlers = make_mcp_handlers(registry=make_registry(sample, other), checks=checks)
    result = WriteResult(applied=True, results=[])
    # 実行
    returned = _recheck_after(result, str(work), handlers)
    # 検証
    assert returned is result
    assert checks.calls == [["sample"]]


def test_recheck_after_when_not_applied(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
) -> None:
    """適用していないときは検査し直さない（正常系）。"""
    # 準備
    work = tmp_path / "work"
    sample = make_served_source(
        id="sample", root=tmp_path / "sample", scope_write=[str(work)], scope_read=[]
    )
    checks = _RecordingChecks()
    handlers = make_mcp_handlers(registry=make_registry(sample), checks=checks)
    result = WriteResult(applied=False, results=[])
    # 実行
    returned = _recheck_after(result, str(work), handlers)
    # 検証
    assert returned is result
    assert checks.calls == []


def test_docs_tool_register(make_mcp_handlers: Callable[..., Handlers]) -> None:
    """1 行の登録（正常系）。"""
    # 準備
    row = DOCS_TOOLS[0]
    mcp = MCPServer("test")
    # 実行
    row.register(mcp, make_mcp_handlers())
    tools = asyncio.run(mcp.list_tools())
    # 検証
    assert [tool.name for tool in tools] == [row.name]
    assert tools[0].annotations == row.annotations
