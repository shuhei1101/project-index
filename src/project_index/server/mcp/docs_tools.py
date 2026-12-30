"""文書の MCP のツールの表（名前・注釈・要求のモデル・サービスの呼び出し・描画）。"""

import inspect
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, runtime_checkable

from mcp.types import CallToolResult, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from project_index.features.access.workplace import available_sources
from project_index.features.changes.render import render_changes_markdown
from project_index.features.changes.service import list_changes
from project_index.features.changes.types import ChangesRequest, ChangesResult
from project_index.features.describe.render import render_describe_markdown
from project_index.features.describe.service import describe
from project_index.features.describe.types import (
    DescribeRequest,
    KindSchemaResult,
    SourceGuideResult,
    SourceListResult,
)
from project_index.features.related.render import render_related_markdown
from project_index.features.related.service import trace_related
from project_index.features.related.types import RelatedRequest, RelatedResult
from project_index.features.search.render import render_search_markdown
from project_index.features.search.service import search_docs
from project_index.features.search.terms import list_match_words, render_match_words_markdown
from project_index.features.search.types import (
    MatchWordsRequest,
    MatchWordsResult,
    SearchRequest,
    SearchResult,
)
from project_index.features.write.commit_target import write_lock_keys
from project_index.features.write.service import delete_docs, write_docs
from project_index.features.write.text_files import load_text_files
from project_index.features.write.types import (
    DeleteRequest,
    DeleteResult,
    WriteOptions,
    WriteResult,
    WriteToolRequest,
)
from project_index.server.mcp.result import (
    DOCS_MCP_SERVER,
    ToolRow,
    to_tool_result,
    tool_error,
    tool_prompt_id,
    tool_unexpected_error,
)
from project_index.shared.deadline import (
    CallLimits,
    RequestLimits,
    request_limits,
    start_deadline,
)
from project_index.shared.errors import ProjectIndexError
from project_index.shared.narrowing import is_list

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from project_index.features.write.locks import WriteLockKeys
    from project_index.server.deps import Handlers
    from project_index.shared.runtime import RequestRecord

logger = logging.getLogger(__name__)

type DescribeResult = SourceListResult | SourceGuideResult | KindSchemaResult


@runtime_checkable
class DocsWaits(Protocol):
    """要求が指す配信元とワークツリーの読み込みを待つ MCP（文書の MCP の組み立てが作る MCP）。"""

    async def wait_sources(self, request: BaseModel, handlers: Handlers) -> None:
        """要求が指す配信元の行の読み込みだけを待つ。"""
        ...

    async def prepare_worktree(self, request: BaseModel, handlers: Handlers) -> None:
        """要求が指すワークツリーの初めての読み込みを上限まで待つ。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class DocsTool[RequestT: BaseModel, ResultT]:
    """文書の MCP のツール 1 つの登録に要る値を持つ行。"""

    name: str
    annotations: ToolAnnotations
    request: type[RequestT]
    call: Callable[[Handlers, RequestT, CallLimits], ResultT]
    # `None` は常に JSON（書き込み・削除）
    render: Callable[[ResultT, RequestT], str] | None
    # サービスを呼ぶ前に、ワークツリーの読み込みの待ちを await する
    prepares_worktree: bool = False
    # 書き込みの排他のキーの解決の結果で、書き込みの関所を握ってからサービスを呼ぶ
    locks_write: bool = False

    def register(self, mcp: MCPServer, handlers: Handlers) -> None:
        """この行のツールを MCP に登録する。"""
        description = handlers.prompts.render(tool_prompt_id(DOCS_MCP_SERVER, self.name))

        async def tool(**arguments: object) -> CallToolResult:
            # 期限は要求を受けた時刻から数える
            started = time.monotonic()
            limits = CallLimits(
                write_deadline=start_deadline("docs_mcp_write_deadline_sec", started=started),
                respond_by=start_deadline("docs_mcp_response_sec", started=started),
            )
            waits = RequestLimits(
                source_load=start_deadline("source_load_sec", started=started),
                respond_by=limits.respond_by,
            )
            # ツールの呼び出し 1 回を要求の記録の範囲にし、記録の行を 1 行にする
            with request_limits(waits), handlers.slots.request(self.name) as record:
                return await self._call(mcp, handlers, record, arguments, limits)

        tool.__signature__ = _signature(self.request)
        tool.__doc__ = description
        mcp.tool(name=self.name, description=description, annotations=self.annotations)(tool)

    async def _call(
        self,
        mcp: MCPServer,
        handlers: Handlers,
        record: RequestRecord,
        arguments: dict[str, object],
        limits: CallLimits,
    ) -> CallToolResult:
        """要求のモデルを作り、配信元とワークツリーの読み込みを待ってサービスを呼ぶ。"""
        if not isinstance(mcp, DocsWaits):
            msg = f"{self.name}: 文書の MCP の組み立てが作った MCP に登録してください"
            raise TypeError(msg)
        try:
            request = self.request(**arguments)
            record.sources = _record_sources(request)
            # 読み込みを待つ間も要求の応答中として数え、要求が待っていない行の読み込みを休ませる
            with handlers.gate.foreground():
                await mcp.wait_sources(request, handlers)
            # "*" の要求は、読み込みを待った後の配信中の配信元を記録に残す
            if _names_every(request):
                record.sources = [source.id for source in handlers.registry.served()]
            # ワークツリーの初めての読み込みを上限まで待つ
            if self.prepares_worktree:
                await mcp.prepare_worktree(request, handlers)
            result = await self._run_service(handlers, request, limits)
            fmt: Literal["markdown", "json"] = getattr(request, "format", "json")
            render = self.render
            if render is None:
                return to_tool_result(result, fmt, None)
            return to_tool_result(result, fmt, lambda value: render(value, request))
        except (ProjectIndexError, ValidationError) as error:
            return tool_error(error)
        except Exception as error:
            logger.exception("ツールの処理に失敗した（%s）", self.name)
            return tool_unexpected_error(error)

    async def _run_service(
        self, handlers: Handlers, request: RequestT, limits: CallLimits
    ) -> ResultT:
        """サービスを文書の MCP の実行スロットで呼ぶ（書き込み・削除は書き込みの関所を実行スロットの外で握る）。"""
        call = self.call
        # 書き込みの関所を持たないツール: サービスの処理の間は要求の応答中として数え、裏の検査と書き出しを休ませる
        if not self.locks_write:
            with handlers.gate.foreground():
                return await handlers.slots.run_docs(call, handlers, request, limits)
        # 書き込み・削除: 握る排他のキーを実行スロットで求め、関所は実行スロットの外で待つ
        with handlers.gate.foreground():
            keys = await handlers.slots.run_docs(_lock_keys, request, handlers)
        async with handlers.write_gates.hold(keys, limits.write_deadline):
            with handlers.gate.foreground():
                return await handlers.slots.run_docs(call, handlers, request, limits)


def _lock_keys(request: BaseModel, handlers: Handlers) -> WriteLockKeys:
    """書き込み・削除の要求が握る書き込みの排他のキーを求める。"""
    if not isinstance(request, WriteOptions | DeleteRequest):
        msg = f"書き込みの関所を握れない要求: {type(request).__name__}"
        raise TypeError(msg)
    return write_lock_keys(request, registry=handlers.registry)


def _signature(model: type[BaseModel]) -> inspect.Signature:
    """要求のモデルのフィールドを、ツールの入力のスキーマにするキーワード引数にする。"""
    parameters: list[inspect.Parameter] = []
    for name, info in model.model_fields.items():
        annotation: object = info.annotation
        extras: dict[str, str] = {}
        if info.alias:
            # `from` は Python の予約語なので、属性は `from_`・入力のスキーマでは `from` にする
            extras["validation_alias"] = info.alias
        if info.description:
            # 要求のモデルのフィールドの説明を、入力のスキーマの項目の説明に出す
            extras["description"] = info.description
        if extras:
            annotation = Annotated[annotation, Field(**extras)]  # pyright: ignore[reportArgumentType, reportCallIssue]
        default = (
            inspect.Parameter.empty
            if info.is_required()
            else info.get_default(call_default_factory=True)
        )
        parameters.append(
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=annotation
            )
        )
    return inspect.Signature(parameters, return_annotation=CallToolResult)


def _record_sources(request: BaseModel) -> list[str]:
    """要求の記録に残す配信元の ID の並び（指さないときは空）を返す。"""
    source: object = getattr(request, "source", None)
    if isinstance(source, str):
        return [] if source == "*" else [source]
    if is_list(source):
        return [item for item in source if isinstance(item, str) and item != "*"]
    return []


def _names_every(request: BaseModel) -> bool:
    """要求の source が "*" を含むか。"""
    source: object = getattr(request, "source", None)
    return source == "*" or (is_list(source) and "*" in source)


def _recheck_after[R: (WriteResult, DeleteResult)](
    result: R, cwd: str | None, handlers: Handlers
) -> R:
    """書き込み・削除を適用したとき、作業場所から書き込める配信元を裏で検査し直して結果を返却する。"""
    if result.applied:
        sources = [
            handlers.registry.get(item.source_id)
            for item in available_sources(cwd, registry=handlers.registry)
            if item.access == "write"
        ]
        handlers.checks.refresh_later(handlers.store, sources)
    return result


def _search(handlers: Handlers, request: SearchRequest, limits: CallLimits) -> SearchResult:
    """文書の検索を呼ぶ。"""
    return search_docs(
        request,
        registry=handlers.registry,
        store=handlers.store,
        checker=handlers.checker,
        seen=handlers.seen,
    )


def _describe(handlers: Handlers, request: DescribeRequest, limits: CallLimits) -> DescribeResult:
    """配信元の説明を呼ぶ。"""
    return describe(
        request,
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )


def _changes(handlers: Handlers, request: ChangesRequest, limits: CallLimits) -> ChangesResult:
    """変更の一覧を呼ぶ。"""
    return list_changes(
        request, registry=handlers.registry, store=handlers.store, seen=handlers.seen
    )


def _related(handlers: Handlers, request: RelatedRequest, limits: CallLimits) -> RelatedResult:
    """関連のたどりを呼ぶ。"""
    return trace_related(
        request, registry=handlers.registry, store=handlers.store, seen=handlers.seen
    )


def _write(handlers: Handlers, request: WriteToolRequest, limits: CallLimits) -> WriteResult:
    """指定されたファイルを読み込んでから文書の書き込みを呼び、結果を書き込みの後の検査の流し直しへ指定する。"""
    result = write_docs(
        load_text_files(request),
        registry=handlers.registry,
        store=handlers.store,
        checker=handlers.checker,
        seen=handlers.seen,
        locks=handlers.locks,
        repo_locks=handlers.repo_locks,
        timeout_sec=handlers.terminal.timeouts.script_sec,
        limits=limits,
    )
    return _recheck_after(result, request.cwd, handlers)


def _delete(handlers: Handlers, request: DeleteRequest, limits: CallLimits) -> DeleteResult:
    """文書の削除を呼び、結果を書き込みの後の検査の流し直しへ指定する。"""
    result = delete_docs(
        request,
        registry=handlers.registry,
        store=handlers.store,
        checker=handlers.checker,
        locks=handlers.locks,
        repo_locks=handlers.repo_locks,
        timeout_sec=handlers.terminal.timeouts.script_sec,
        limits=limits,
    )
    return _recheck_after(result, request.cwd, handlers)


def _match_words(
    handlers: Handlers, request: MatchWordsRequest, limits: CallLimits
) -> MatchWordsResult:
    """用語の一覧を呼ぶ。"""
    return list_match_words(request, registry=handlers.registry, store=handlers.store)


READ_ONLY = ToolAnnotations(read_only_hint=True)

# 文書の MCP が登録するツールの行（登録の順）。
# ツールの登録とプロンプトの ID の並びはこの表から作るため、ツールの追加・削除ではこの表のみを変える
DOCS_TOOLS: tuple[ToolRow, ...] = (
    DocsTool[SearchRequest, SearchResult](
        name="search_docs",
        annotations=READ_ONLY,
        request=SearchRequest,
        call=_search,
        render=lambda result, request: render_search_markdown(
            result, source_label=result.source_label
        ),
        prepares_worktree=True,
    ),
    DocsTool[DescribeRequest, DescribeResult](
        name="describe",
        annotations=READ_ONLY,
        request=DescribeRequest,
        call=_describe,
        render=lambda result, request: render_describe_markdown(result),
    ),
    DocsTool[ChangesRequest, ChangesResult](
        name="list_changes",
        annotations=READ_ONLY,
        request=ChangesRequest,
        call=_changes,
        render=lambda result, request: render_changes_markdown(
            result, source_label=str(request.source or "作業中の配信元")
        ),
    ),
    DocsTool[RelatedRequest, RelatedResult](
        name="trace_related",
        annotations=READ_ONLY,
        request=RelatedRequest,
        call=_related,
        render=lambda result, request: render_related_markdown(result),
    ),
    DocsTool[WriteToolRequest, WriteResult](
        name="write_docs",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        request=WriteToolRequest,
        call=_write,
        render=None,
        prepares_worktree=True,
        locks_write=True,
    ),
    DocsTool[DeleteRequest, DeleteResult](
        name="delete_docs",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        request=DeleteRequest,
        call=_delete,
        render=None,
        prepares_worktree=True,
        locks_write=True,
    ),
    DocsTool[MatchWordsRequest, MatchWordsResult](
        name="list_match_words",
        annotations=READ_ONLY,
        request=MatchWordsRequest,
        call=_match_words,
        render=lambda result, request: render_match_words_markdown(result),
    ),
)
