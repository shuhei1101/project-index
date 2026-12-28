"""管理の MCP の組み立て。"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import BaseModel, ConfigDict, ValidationError

from project_index.features.admin.check_project import check_project
from project_index.features.admin.render import (
    render_check,
    render_reload,
    render_status,
    render_write_nav,
)
from project_index.features.admin.service import (
    get_status,
    reload_config,
)
from project_index.features.admin.try_convert import try_convert
from project_index.features.admin.types import (
    CheckProjectRequest,
    CheckProjectResult,
    FormatRequest,
    ReloadResult,
    ServerStatus,
    TryConvertRequest,
    TryConvertResult,
    WriteNavRequest,
    WriteNavResult,
)
from project_index.features.admin.write_nav import write_nav
from project_index.features.lifecycle.types import RestartResult, UpdateResult
from project_index.features.lifecycle.update import update_clone
from project_index.features.settings.query import load_terminal_config
from project_index.server.mcp.result import (
    ADMIN_MCP_SERVER,
    ToolRow,
    to_tool_result,
    tool_error,
    tool_prompt_id,
)
from project_index.shared.deadline import RequestLimits, request_limits, start_deadline
from project_index.shared.errors import ProjectIndexError

if TYPE_CHECKING:
    from project_index.server.deps import Handlers

logger = logging.getLogger(__name__)

ADMIN_MCP_NAME = "project-index-admin"

__all__ = [
    "ADMIN_MCP_NAME",
    "ADMIN_TOOLS",
    "build_admin_mcp",
    "check_project",
    "get_status",
    "reload_config",
    "try_convert",
    "update_clone",
    "write_nav",
]


class NoArguments(BaseModel):
    """引数を持たないツールの引数。"""

    model_config = ConfigDict(extra="forbid")


def _signature(model: type[BaseModel]) -> inspect.Signature:
    """要求のモデルのフィールドを、ツールの入力のスキーマにするキーワード引数にする。"""
    parameters = [
        inspect.Parameter(
            name,
            inspect.Parameter.KEYWORD_ONLY,
            default=inspect.Parameter.empty
            if info.is_required()
            else info.get_default(call_default_factory=True),
            annotation=info.annotation,
        )
        for name, info in model.model_fields.items()
    ]
    return inspect.Signature(parameters, return_annotation=CallToolResult)


@dataclass(frozen=True, slots=True, kw_only=True)
class AdminTool[RequestT: BaseModel, ResultT]:
    """管理の MCP のツール 1 つの登録に要る値を持つ行。"""

    name: str
    annotations: ToolAnnotations
    request: type[RequestT]
    call: Callable[[Handlers, RequestT], ResultT]
    # `None` は常に JSON
    render: Callable[[ResultT], str] | None
    # サービスを呼ぶ前に、配信元の読み込みを待つ
    waits_loaded: bool = False

    def register(self, mcp: MCPServer, handlers: Handlers) -> None:
        """この行のツールを MCP に登録する。"""
        description = handlers.prompts.render(tool_prompt_id(ADMIN_MCP_SERVER, self.name))

        async def tool(**arguments: object) -> CallToolResult:
            try:
                request = self.request(**arguments)
                limits = RequestLimits(source_load=start_deadline("admin_mcp_source_load_sec"))
                with request_limits(limits):
                    if self.waits_loaded:
                        await handlers.registry.wait_loaded()
                    # 文書の MCP の実行スロットが埋まっていても待たない、管理の MCP の専用の実行スロット
                    result = await handlers.slots.run_admin(self.call, handlers, request)
                fmt: Literal["markdown", "json"] = getattr(request, "format", "json")
                return to_tool_result(result, fmt, self.render)
            except (ProjectIndexError, ValidationError) as error:
                return tool_error(error)
            except Exception:
                logger.exception("ツールの処理に失敗した（%s）", self.name)
                raise

        tool.__signature__ = _signature(self.request)
        tool.__doc__ = description
        mcp.tool(name=self.name, description=description, annotations=self.annotations)(tool)


def _update(handlers: Handlers, request: NoArguments) -> UpdateResult:
    """呼ばれた時点の端末の設定を再読み込みして（違反なら更新せずに伝える）クローンを更新する。"""
    return update_clone(
        handlers.terminal.clone,
        control=handlers.restart,
        mdmark_ref=load_terminal_config(
            handlers.terminal.file, settings=handlers.settings
        ).mdmark_ref,
    )


READ_ONLY = ToolAnnotations(read_only_hint=True)

# 管理の MCP が登録するツールの行（登録の順）
ADMIN_TOOLS: tuple[ToolRow, ...] = (
    AdminTool[FormatRequest, ServerStatus](
        name="status",
        annotations=READ_ONLY,
        request=FormatRequest,
        call=lambda handlers, request: get_status(handlers),
        render=render_status,
    ),
    AdminTool[FormatRequest, ReloadResult](
        name="reload",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        request=FormatRequest,
        call=lambda handlers, request: reload_config(handlers),
        render=render_reload,
        waits_loaded=True,
    ),
    AdminTool[NoArguments, RestartResult](
        name="restart",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        request=NoArguments,
        call=lambda handlers, request: handlers.restart.request(),
        render=None,
    ),
    AdminTool[NoArguments, UpdateResult](
        name="update",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        request=NoArguments,
        call=_update,
        render=None,
        waits_loaded=True,
    ),
    AdminTool[CheckProjectRequest, CheckProjectResult](
        name="check_project",
        annotations=READ_ONLY,
        request=CheckProjectRequest,
        call=lambda handlers, request: check_project(request, handlers=handlers),
        render=render_check,
        waits_loaded=True,
    ),
    AdminTool[TryConvertRequest, TryConvertResult](
        name="try_convert",
        annotations=READ_ONLY,
        request=TryConvertRequest,
        call=lambda handlers, request: try_convert(request, handlers=handlers),
        render=None,
        waits_loaded=True,
    ),
    AdminTool[WriteNavRequest, WriteNavResult](
        name="write_nav",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        request=WriteNavRequest,
        call=lambda handlers, request: write_nav(request, handlers=handlers),
        render=render_write_nav,
        waits_loaded=True,
    ),
)


def build_admin_mcp(handlers: Handlers) -> MCPServer:
    """管理の MCP のツールの表のツールを持つ管理の MCP を作る。"""
    mcp = MCPServer(ADMIN_MCP_NAME)
    for row in ADMIN_TOOLS:
        row.register(mcp, handlers)
    return mcp
