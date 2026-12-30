"""2 つの MCP が描画するプロンプトの ID の並び。

2 つのツールの表が `result.py` を import するため、循環しないように `result.py` とは別のファイルに配置する。
"""

from project_index.server.mcp.admin import ADMIN_TOOLS
from project_index.server.mcp.docs_tools import DOCS_TOOLS
from project_index.server.mcp.result import (
    ADMIN_MCP_SERVER,
    DOCS_INSTRUCTIONS_PROMPT_ID,
    DOCS_MCP_SERVER,
    tool_prompt_id,
)


def mcp_prompt_ids() -> list[str]:
    """2 つの MCP が描画するプロンプトの ID を並べる（起動の `required` に指定する）。"""
    return [
        DOCS_INSTRUCTIONS_PROMPT_ID,
        *(tool_prompt_id(DOCS_MCP_SERVER, row.name) for row in DOCS_TOOLS),
        *(tool_prompt_id(ADMIN_MCP_SERVER, row.name) for row in ADMIN_TOOLS),
    ]
