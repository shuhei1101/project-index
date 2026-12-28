"""読み取り API のルート（`/sources` の下）。"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Query
from fastapi.responses import Response

from project_index.features.history.query import list_refs
from project_index.features.read.files import get_file
from project_index.features.read.paths import read_target
from project_index.features.read.search import (
    SEARCH_LIMIT_DEFAULT,
    SEARCH_LIMIT_MAX,
    SEARCH_QUERY_MAX,
    search_words,
)
from project_index.features.read.service import (
    get_decision,
    get_document,
    get_source_config,
    list_decisions,
    list_documents,
)
from project_index.features.read.types import (
    DecisionListResponse,
    DecisionResponse,
    DocumentListResponse,
    DocumentValueResponse,
    RawFile,
    RefsResponse,
    SearchResult,
    SourceConfigResponse,
)
from project_index.features.search.search_exclude import exclusion_flags
from project_index.features.settings.types import SettingsSourcesResponse
from project_index.server.deps import HandlersDep
from project_index.server.error_handlers import PROBLEM_RESPONSES, problem_of
from project_index.shared.deadline import RequestLimits, request_limits, start_deadline
from project_index.shared.errors import (
    DecisionNotFoundError,
    DocumentNotFoundError,
    ProjectIndexError,
    RefNotFoundError,
    SourceFileNotFoundError,
    SourceNotServedError,
    UnknownSourceError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.server.deps import Handlers

REFS_COMMITS_DEFAULT = 20
# ファイルの中身の取得の応答に付けるヘッダー（種類を推測させず、直接開いてもスクリプトを動かさない）
FILE_RESPONSE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}
# ファイルの中身の取得の 200 の本文を OpenAPI に宣言する値
FILE_RESPONSE_OPENAPI: dict[int | str, dict[str, object]] = {
    200: {
        "description": "ファイルのバイト列（`Content-Type` は拡張子から決める）",
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}
REFS_COMMITS_MAX = 100


def _not_found_fields(
    error: ProjectIndexError, source_id: str, value: str
) -> dict[str, str] | None:
    """404 の problem+json に加える `missing` と `value` を作る（404 にしないエラーは `None`）。"""
    if isinstance(error, UnknownSourceError):
        return {"missing": "source", "value": error.source_id}
    if isinstance(error, SourceNotServedError):
        return {"missing": "not_served", "value": source_id}
    if isinstance(error, RefNotFoundError):
        return {"missing": "ref", "value": error.value}
    if isinstance(error, DocumentNotFoundError | DecisionNotFoundError):
        return {"missing": "doc", "value": value}
    if isinstance(error, SourceFileNotFoundError):
        return {"missing": "file", "value": error.path}
    return None


def _load_limits() -> RequestLimits:
    """配信元の読み込みの待ちだけを持つ、要求の待ちの上限を作る。"""
    return RequestLimits(source_load=start_deadline("source_load_sec"))


async def _run[T](
    handlers: Handlers, source: str, value: str, work: Callable[[], T]
) -> T | Response:
    """配信元の読み込みを待って処理を実行スロットで呼び、見つからなかったものを 404 にする。"""
    # 要求 1 回を要求の記録の範囲にする（ルートの名前はサービスの関数の名前から取る）
    route_name = getattr(getattr(work, "func", work), "__name__", "read").lstrip("_")
    with request_limits(_load_limits()), handlers.slots.request(route_name, sources=[source]):
        # 読み込みを待つ間も要求の応答中として数え、要求が待っていない行の読み込みを休ませる
        with handlers.gate.foreground():
            await handlers.registry.wait_for(ids=[source])
        try:
            # サービスの処理の間は要求の応答中として数え、裏の検査と書き出しを休ませる
            with handlers.gate.foreground():
                return await handlers.slots.run_docs(work)
        except ProjectIndexError as error:
            fields = _not_found_fields(error, source, value)
            # 404 にしないエラー: 例外の変換に任せる
            if fields is None:
                raise
            return problem_of(error, fields)


def _source_config(handlers: Handlers, source: str, schemas: bool) -> SourceConfigResponse:
    """配信元の設定を返す。"""
    target, _ = read_target(source, None, registry=handlers.registry)
    return get_source_config(target, store=handlers.store, schemas=schemas)


def _documents(
    handlers: Handlers, source: str, ref: str | None, values: bool, common_keys: bool
) -> DocumentListResponse:
    """リビジョンの文書の一覧を返す。"""
    target, _ = read_target(source, ref, registry=handlers.registry)
    return list_documents(target, store=handlers.store, values=values, common_keys=common_keys)


def _document(
    handlers: Handlers, source: str, path: str, ref: str | None, doc_id: str | None
) -> DocumentValueResponse:
    """リビジョンの文書 1 件を返す。"""
    target, _ = read_target(source, ref, registry=handlers.registry)
    return get_document(
        target, path, doc_id=doc_id, store=handlers.store, converter=handlers.converter
    )


def _file(handlers: Handlers, source: str, path: str, ref: str | None) -> RawFile:
    """リビジョンのファイルの中身を返す。"""
    target, _ = read_target(source, ref, registry=handlers.registry)
    return get_file(target, path, store=handlers.store)


async def _file_response(handlers: Handlers, source: str, path: str, ref: str | None) -> Response:
    """ファイルの中身を、`Content-Type` と 2 つのヘッダーを付けた応答にする。"""
    result = await _run(handlers, source, path, partial(_file, handlers, source, path, ref))
    # 404 にしたエラーは problem+json の応答のまま返す
    if isinstance(result, Response):
        return result
    # media_type で渡すと text/* に charset を足すため、Content-Type をヘッダーでそのまま指定する
    headers = {"Content-Type": result.media_type, **FILE_RESPONSE_HEADERS}
    return Response(content=result.content, headers=headers)


def _decisions(handlers: Handlers, source: str) -> DecisionListResponse:
    """検討事項の一覧を返す。"""
    return DecisionListResponse(decisions=list_decisions(handlers.registry.get(source)))


def _decision(handlers: Handlers, source: str, decision_id: str) -> DecisionResponse:
    """検討事項 1 件を返す。"""
    return get_decision(handlers.registry.get(source), decision_id)


def _search(
    handlers: Handlers,
    source: str,
    ref: str | None,
    query: str,
    limit: int,
    include_excluded: bool,
) -> SearchResult:
    """検索の対象の行の文書から語を探す。"""
    target, _ = read_target(source, ref, registry=handlers.registry)
    found = [
        item
        for item in handlers.store.load(target).documents
        if target.source.table(item.kind).search
    ]
    today = datetime.now(UTC).astimezone().date()
    flags = exclusion_flags(target, found, store=handlers.store, today=today)
    return search_words(found, query, limit, excluded=flags, include_excluded=include_excluded)


def _refs(handlers: Handlers, source: str, commits: int) -> RefsResponse:
    """ブランチ・タグ・最近の commit を返す。"""
    result = list_refs(handlers.registry.get(source), commits=commits)
    return RefsResponse.model_validate(result.model_dump())


def build_read_router() -> APIRouter:
    """読み取り API のルートを持つルーターを作る。"""
    router = APIRouter(tags=["read"], responses=PROBLEM_RESPONSES)

    @router.get("/sources", name="list_sources")
    async def sources(
        handlers: HandlersDep, include_loading: bool = False
    ) -> SettingsSourcesResponse:
        if include_loading:
            return SettingsSourcesResponse.from_statuses(handlers.registry.statuses_with_loading())
        with request_limits(_load_limits()):
            await handlers.registry.wait_loaded()
        return SettingsSourcesResponse.from_statuses(handlers.registry.statuses())

    @router.get(
        "/sources/{source}/config", name="get_source_config", response_model=SourceConfigResponse
    )
    async def config(
        handlers: HandlersDep, source: str, schemas: bool = False
    ) -> SourceConfigResponse | Response:
        return await _run(handlers, source, "", partial(_source_config, handlers, source, schemas))

    @router.get(
        "/sources/{source}/docs", name="list_documents", response_model=DocumentListResponse
    )
    async def documents(
        handlers: HandlersDep,
        source: str,
        ref: str | None = None,
        values: bool = False,
        common_keys: bool = False,
    ) -> DocumentListResponse | Response:
        return await _run(
            handlers, source, "", partial(_documents, handlers, source, ref, values, common_keys)
        )

    @router.get(
        "/sources/{source}/docs/{path:path}",
        name="get_document",
        response_model=DocumentValueResponse,
    )
    async def document(
        handlers: HandlersDep,
        source: str,
        path: str,
        ref: str | None = None,
        doc_id: Annotated[str | None, Query(alias="id")] = None,
    ) -> DocumentValueResponse | Response:
        return await _run(
            handlers, source, path, partial(_document, handlers, source, path, ref, doc_id)
        )

    @router.get(
        "/sources/{source}/decisions", name="list_decisions", response_model=DecisionListResponse
    )
    async def decisions(handlers: HandlersDep, source: str) -> DecisionListResponse | Response:
        return await _run(handlers, source, "", partial(_decisions, handlers, source))

    @router.get(
        "/sources/{source}/decisions/{decision_id}",
        name="get_decision",
        response_model=DecisionResponse,
    )
    async def decision(
        handlers: HandlersDep, source: str, decision_id: str
    ) -> DecisionResponse | Response:
        return await _run(
            handlers, source, decision_id, partial(_decision, handlers, source, decision_id)
        )

    @router.get("/sources/{source}/search", name="search_words", response_model=SearchResult)
    async def search(
        handlers: HandlersDep,
        source: str,
        q: Annotated[str, Query(min_length=1, max_length=SEARCH_QUERY_MAX)],
        ref: str | None = None,
        limit: Annotated[int, Query(ge=1, le=SEARCH_LIMIT_MAX)] = SEARCH_LIMIT_DEFAULT,
        include_excluded: bool = False,
    ) -> SearchResult | Response:
        return await _run(
            handlers,
            source,
            "",
            partial(_search, handlers, source, ref, q, limit, include_excluded),
        )

    @router.get("/sources/{source}/refs", name="list_refs", response_model=RefsResponse)
    async def refs(
        handlers: HandlersDep,
        source: str,
        commits: Annotated[int, Query(ge=0, le=REFS_COMMITS_MAX)] = REFS_COMMITS_DEFAULT,
    ) -> RefsResponse | Response:
        return await _run(handlers, source, "", partial(_refs, handlers, source, commits))

    _add_file_route(router)
    return router


def _add_file_route(router: APIRouter) -> None:
    """ファイルの中身の取得のルートをルーターに加える。"""

    @router.get(
        "/sources/{source}/files/{path:path}",
        name="get_file",
        response_class=Response,
        responses=FILE_RESPONSE_OPENAPI,
    )
    async def file(
        handlers: HandlersDep, source: str, path: str, ref: str | None = None
    ) -> Response:
        return await _file_response(handlers, source, path, ref)
