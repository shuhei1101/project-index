"""文書の MCP の組み立て。"""

import asyncio
import functools
import logging
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.types import DiscoverResult, RequestParams
from pydantic import BaseModel

from project_index.features.access.service import (
    resolve_read_targets,
    resolve_write_target,
)
from project_index.features.search.types import SearchRequest
from project_index.features.write.types import (
    DeleteRequest,
    WriteOptions,
)
from project_index.server.mcp.docs_tools import DOCS_TOOLS
from project_index.server.mcp.result import DOCS_INSTRUCTIONS_PROMPT_ID
from project_index.shared.deadline import request_limits, source_load_deadline
from project_index.shared.errors import ProjectIndexError, WorktreeLoadingError
from project_index.shared.narrowing import is_list
from project_index.shared.timeouts import limit_text

if TYPE_CHECKING:
    from pathlib import Path

    from mcp.server.context import ServerRequestContext
    from mcp.server.lowlevel.server import NotificationOptions
    from mcp.server.models import InitializationOptions

    from project_index.features.access.types import Target
    from project_index.server.deps import Handlers

logger = logging.getLogger(__name__)

DOCS_MCP_NAME = "project-index"
# 文書の MCP の instructions 全体の字数の上限
INSTRUCTIONS_MAX_CHARS = 4096
__all__ = [
    "DOCS_MCP_NAME",
    "INSTRUCTIONS_MAX_CHARS",
    "DocsMCPServer",
    "build_docs_mcp",
]


class _WaitTarget(TypedDict, total=False):
    """配信元の行の読み込みの待ちの引数。"""

    ids: list[str]
    cwd: str
    every: bool


def _wait_target(request: BaseModel) -> _WaitTarget:
    """要求のモデルから、待つ配信元の行を決める指す行の待ちの引数を作る。"""
    source: object = getattr(request, "source", None)
    if source == "*" or (is_list(source) and "*" in source):
        return {"every": True}
    if isinstance(source, str):
        return {"ids": [source]}
    if is_list(source):
        return {"ids": [str(item) for item in source]}
    # 作業範囲の外の一覧は、全ての配信元の説明を並べる
    if getattr(request, "outside_scope", False):
        return {"every": True}
    worktree: object = getattr(request, "worktree", None)
    # 絶対パスでない worktree は、待った後の解決で断るため、指す行の判定に使わない
    if isinstance(worktree, str) and os.path.isabs(worktree):
        return {"cwd": worktree}
    cwd: object = getattr(request, "cwd", None)
    return {"cwd": str(cwd)} if cwd else {}


def _worktree_target(
    request: SearchRequest | WriteOptions | DeleteRequest,
    handlers: Handlers,
    *,
    reload_worktree: bool,
) -> Target | None:
    """要求が指すワークツリーの場所を解く（ワークツリーでなければ `None`）。"""
    if isinstance(request, SearchRequest):
        targets = resolve_read_targets(
            registry=handlers.registry,
            source=request.source,
            worktree=request.worktree,
            cwd=request.cwd,
            outside_scope=request.outside_scope,
            reload_worktree=reload_worktree,
        )
        # 複数の配信元を横断する要求は、ワークツリーを指さない
        if len(targets) != 1:
            return None
        target = targets[0]
    else:
        target = resolve_write_target(
            registry=handlers.registry,
            source=request.source,
            worktree=request.worktree,
            cwd=request.cwd,
            reload_worktree=reload_worktree,
        )
    return target if target.worktree is not None else None


def _load_worktree(
    request: SearchRequest | WriteOptions | DeleteRequest, handlers: Handlers
) -> object:
    """ワークツリーの設定を再読み込みして場所を解き直し、まだ読み込んでいなければ文書を集める。"""
    # 再読み込みは設定が変わっていなければキャッシュで返り、検証に通らなければ例外を伝える
    target = _worktree_target(request, handlers, reload_worktree=True)
    # 解き直した場所がワークツリーでないか、読み込み済みなら集めない
    if target is None or handlers.store.has_worktree(target):
        return None
    return handlers.store.load(target)


async def _load_worktree_recorded(
    request: SearchRequest | WriteOptions | DeleteRequest, handlers: Handlers, source_id: str
) -> object:
    """ワークツリーの読み込みを、呼び出し元と別の要求の記録の範囲で動かす（時間切れの後も 1 行残す）。"""
    # 呼び出し元が待つのをやめた後も要求の応答中として数え、要求が待っていない行の読み込みを休ませる
    # 結果をほかの要求も使用するため、呼び出した要求の応答の上限で止めない
    with (
        request_limits(None),
        handlers.slots.request("worktree_load", sources=[source_id]),
        handlers.gate.foreground(),
    ):
        return await handlers.slots.run_docs(_load_worktree, request, handlers)


async def _ensure_worktree(
    request: SearchRequest | WriteOptions | DeleteRequest,
    handlers: Handlers,
    loads: dict[Path, asyncio.Future[object]],
) -> None:
    """要求が指すワークツリーの初めての読み込みを上限まで待ち、終わらなければ読み込み中のエラーを送る。"""
    if isinstance(request, SearchRequest) and request.ref is not None:
        return
    try:
        # 待つワークツリーを決めるだけなので、ワークツリーの設定は再読み込みしない
        target = await handlers.slots.run_docs(
            functools.partial(_worktree_target, request, handlers, reload_worktree=False)
        )
    except ProjectIndexError:
        # 解けない要求は、サービスが同じ解決で同じエラーを返す
        return
    if target is None:
        return
    root = target.base
    task = loads.get(root)
    # 同じワークツリーの読み込みは 1 つだけ動かし、後の要求は同じ読み込みを待つ
    if task is None or task.done():
        # 設定の再読み込みと文書の読み込みを、待ちの上限の内で待つ 1 つのタスクにする
        task = asyncio.ensure_future(_load_worktree_recorded(request, handlers, target.source.id))
        loads[root] = task

        def forget(done: asyncio.Future[object], root: Path = root) -> None:
            if loads.get(root) is done:
                del loads[root]

        task.add_done_callback(forget)
    # 配信元の行の読み込みと同じ期限で待ち、2 つの待ちの合計を上限に収める
    deadline = source_load_deadline()
    try:
        async with asyncio.timeout(deadline.remaining()):
            await asyncio.shield(task)
    except TimeoutError:
        # 読み込みは止めずに続け、次の要求で同じ読み込みの終わりを待つ
        limit = limit_text(deadline.limit_sec, deadline.key)
        logger.info(
            "ワークツリーを読み込み中のため待たずに返した（%s・%s・%s）",
            target.source.id,
            root,
            limit,
        )
        raise WorktreeLoadingError(
            message=f"{root} を読み込み中です（上限 {limit}）",
            worktree=str(root),
            limit_sec=deadline.limit_sec,
            limit_key=deadline.key,
            next_steps=["時間を空けて同じ呼び出しを再実行してください"],
        ) from None


class DocsMCPServer(MCPServer):
    """`initialize`・`server/discover` のたびに instructions を描き直す文書の MCP。"""

    def __init__(self, name: str, *, instructions: Callable[[], str]) -> None:
        super().__init__(name, instructions=instructions())
        # ワークツリーのパスごとの読み込み中のタスク（イベントループの中だけで触る）
        self._loads: dict[Path, asyncio.Future[object]] = {}
        server = self._lowlevel_server
        create = server.create_initialization_options
        discover = server._handle_discover  # pyright: ignore[reportPrivateUsage]

        # mcp は接続ごとに instructions を作るフックを持たず、どちらの経路も属性を読む
        def create_with_instructions(
            notification_options: NotificationOptions | None = None,
            experimental_capabilities: dict[str, dict[str, object]] | None = None,
            extensions: dict[str, dict[str, object]] | None = None,
        ) -> InitializationOptions:
            server.instructions = instructions()
            return create(notification_options, experimental_capabilities, extensions)

        async def discover_with_instructions(
            ctx: ServerRequestContext[object], params: RequestParams
        ) -> DiscoverResult:
            server.instructions = instructions()
            return await discover(ctx, params)

        setattr(server, "create_initialization_options", create_with_instructions)  # noqa: B010
        server.add_request_handler("server/discover", RequestParams, discover_with_instructions)

    async def wait_sources(self, request: BaseModel, handlers: Handlers) -> None:
        """要求が指す配信元の行の読み込みだけを待つ（指す配信元の決定）。"""
        await handlers.registry.wait_for(**_wait_target(request))

    async def prepare_worktree(self, request: BaseModel, handlers: Handlers) -> None:
        """要求が指すワークツリーの初めての読み込みを上限まで待つ（ワークツリーの読み込みの待ち）。"""
        if isinstance(request, SearchRequest | WriteOptions | DeleteRequest):
            await _ensure_worktree(request, handlers, self._loads)


def _docs_instructions(handlers: Handlers) -> str:
    """プロンプトの文と配信元と使う場面の一覧を上限の字数に収めて描き、並べた配信元の裏の確認を依頼する。"""
    # initialize の中で Git を呼ばないよう、待たずに今のキャッシュを読む
    guided = [source for source in handlers.registry.served() if source.config.when]
    entries = [{"id": source.id, "when": source.config.when[0]} for source in guided]
    omitted = 0
    text = handlers.prompts.render(
        DOCS_INSTRUCTIONS_PROMPT_ID, {"sources": entries, "omitted": omitted}
    )
    # 上限を超える間は、端末の設定の順の末尾から除く
    while len(text) > INSTRUCTIONS_MAX_CHARS and entries:
        entries.pop()
        omitted += 1
        text = handlers.prompts.render(
            DOCS_INSTRUCTIONS_PROMPT_ID, {"sources": entries, "omitted": omitted}
        )
    handlers.registry.refresh_later([source.id for source in guided])
    return text


def build_docs_mcp(handlers: Handlers) -> MCPServer:
    """文書の MCP のツールの表のツールを持つ文書の MCP を作る。"""
    mcp = DocsMCPServer(DOCS_MCP_NAME, instructions=functools.partial(_docs_instructions, handlers))
    for row in DOCS_TOOLS:
        row.register(mcp, handlers)
    return mcp
