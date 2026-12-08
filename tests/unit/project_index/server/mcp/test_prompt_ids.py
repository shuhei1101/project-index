from __future__ import annotations

from project_index.server.mcp.docs_tools import DOCS_TOOLS
from project_index.server.mcp.prompt_ids import mcp_prompt_ids

from project_index.server.mcp.admin import ADMIN_TOOLS


def test_mcp_prompt_ids() -> None:
    """instructions と両方の表のツール（正常系）。"""
    # 準備
    expected_count = 1 + len(DOCS_TOOLS) + len(ADMIN_TOOLS)
    # 実行
    result = mcp_prompt_ids()
    # 検証
    assert len(result) == expected_count
    assert result[0] == "mcp/project-index/instructions"
    assert "mcp/project-index-admin/tools/check-project" in result
