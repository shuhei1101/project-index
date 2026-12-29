"""画面のサーバーが呼ぶ書き込みの API（`POST /sources/{source}/commits`）のルート。"""

from __future__ import annotations

import functools
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from project_index.features.admin.service import reload_config
from project_index.features.write.commit_documents import (
    commit_documents_locked,
    finish_commit_documents,
)
from project_index.features.write.commit_target import write_lock_keys
from project_index.features.write.commit_types import (
    CommitDocumentsBody,
    CommitDocumentsResponse,
    SourceConfigFileResponse,
)
from project_index.features.write.source_config import read_source_config_file
from project_index.server.deps import HandlersDep
from project_index.server.error_handlers import PROBLEM_RESPONSES, problem_of
from project_index.server.origin import require_same_origin
from project_index.shared.deadline import (
    CallLimits,
    RequestLimits,
    request_limits,
    start_deadline,
)
from project_index.shared.errors import SourceNotServedError, UnknownSourceError

if TYPE_CHECKING:
    from project_index.features.write.commit_documents import CommitDocumentsPending
    from project_index.features.write.commit_types import (
        CommitDocumentsRequest,
        CommitDocumentsResult,
    )
    from project_index.server.deps import Handlers


def _commit(
    handlers: Handlers, request: CommitDocumentsRequest, limits: CallLimits
) -> CommitDocumentsPending:
    """書き込みと削除の直コミットのうち排他の中の処理を、配線済みの部品で呼ぶ。"""
    return commit_documents_locked(
        request,
        registry=handlers.registry,
        store=handlers.store,
        checker=handlers.checker,
        locks=handlers.locks,
        repo_locks=handlers.repo_locks,
        timeout_sec=handlers.terminal.timeouts.script_sec,
        state_dir=handlers.terminal.state_dir,
        limits=limits,
    )


def _finish(handlers: Handlers, pending: CommitDocumentsPending) -> CommitDocumentsResult:
    """書き込みと削除の直コミットのうち排他を放した後の処理を呼ぶ。"""
    # 配信元の設定をプッシュした後は、管理の MCP の reload と同じに再読み込みする
    return finish_commit_documents(
        pending, reload_sources=functools.partial(reload_config, handlers)
    )


def _source_config_file(handlers: Handlers, source: str) -> SourceConfigFileResponse | JSONResponse:
    """配信元の設定の原本を返す（配信していない配信元は 404）。"""
    try:
        served = handlers.registry.get_for_docs(source)
    except UnknownSourceError as error:
        # 端末の設定に無い配信元: 読み取り API と同じ missing を添えた 404
        return problem_of(error, {"missing": "source", "value": error.source_id})
    except SourceNotServedError as error:
        # 配信していない配信元: 読み取り API と同じ missing を添えた 404
        return problem_of(error, {"missing": "not_served", "value": source})
    # 書き換える前の project-index.yaml を、コミットするブランチのワークツリーから返す
    return SourceConfigFileResponse.from_domain(read_source_config_file(served))


def build_write_router() -> APIRouter:
    """書き込みの API のルートを持つルーターを作る。"""
    router = APIRouter(
        tags=["write"],
        dependencies=[Depends(require_same_origin)],
        responses=PROBLEM_RESPONSES,
    )

    @router.post("/sources/{source}/commits", name="commit_documents")
    async def commit_documents_route(
        handlers: HandlersDep, source: str, body: CommitDocumentsBody
    ) -> CommitDocumentsResponse:
        # 期限は要求を受けた時刻から数える
        started = time.monotonic()
        limits = CallLimits(
            write_deadline=start_deadline("write_api_write_deadline_sec", started=started),
            respond_by=start_deadline("write_api_response_sec", started=started),
        )
        # 配信元の読み込みは、書き込みの期限を超えて待たない
        source_load = min(
            start_deadline("source_load_sec", started=started),
            limits.write_deadline,
            key=lambda deadline: deadline.limit_sec,
        )
        waits = RequestLimits(source_load=source_load, respond_by=limits.respond_by)
        with (
            request_limits(waits),
            handlers.slots.request("commit_documents", sources=[source]),
        ):
            # 読み込みを待つ間も要求の応答中として数え、裏の検査と書き出しを休ませる
            with handlers.gate.foreground():
                await handlers.registry.wait_for(ids=[source])
            request = body.to_request(source)
            # 握る排他のキーを実行スロットで求め、関所は実行スロットの外で待つ
            with handlers.gate.foreground():
                keys = await handlers.slots.run_docs(
                    functools.partial(write_lock_keys, request, registry=handlers.registry)
                )
            async with handlers.write_gates.hold(keys, limits.write_deadline):
                with handlers.gate.foreground():
                    pending = await handlers.slots.run_docs(
                        functools.partial(_commit, handlers, request, limits)
                    )
            # 衝突したときのスクリプトと配信元の再読み込みは、関所を放した後に動かす
            with handlers.gate.foreground():
                result = await handlers.slots.run_docs(
                    functools.partial(_finish, handlers, pending)
                )
        return CommitDocumentsResponse.from_domain(result)

    @router.get(
        "/sources/{source}/config/file",
        name="get_source_config_file",
        response_model=SourceConfigFileResponse,
    )
    def get_source_config_file(
        handlers: HandlersDep, source: str
    ) -> SourceConfigFileResponse | JSONResponse:
        limits = RequestLimits(source_load=start_deadline("source_load_sec"))
        with request_limits(limits):
            return _source_config_file(handlers, source)

    return router
