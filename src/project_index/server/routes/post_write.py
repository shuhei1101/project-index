"""`POST /_admin/post-write` のルート。"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Body, Request
from pydantic import ValidationError

from project_index.features.post_write.service import build_response, build_tasks, judge_tasks
from project_index.features.post_write.types import PostWriteRequest, PostWriteResponse
from project_index.features.seen.types import SessionKey
from project_index.server.deps import Handlers, HandlersDep
from project_index.shared.errors import ValidationFailedError, Violation
from project_index.shared.json_types import YamlObject


async def _wait_disconnected(request: Request) -> None:
    """接続が切断されるまで待つ。"""
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def _cancel(*tasks: asyncio.Task[object]) -> None:
    """残っているタスクを取り消し、終了を待つ。"""
    for task in tasks:
        task.cancel()
    await asyncio.wait(tasks)


def _validate(payload: YamlObject) -> PostWriteRequest:
    """本文を検証する。違反は 422 にする。"""
    # 既存のハンドラーは本文の検証の失敗を 400 にするため、辞書で受けて自分で検証する
    try:
        return PostWriteRequest.model_validate(payload)
    except ValidationError as error:
        violations = [
            Violation(path=".".join(str(part) for part in item["loc"]), rule=item["msg"])
            for item in error.errors()
        ]
        raise ValidationFailedError(
            message=f"書き込みの後の通知の入力に違反が {len(violations)} 件あります",
            violations=violations,
        ) from error


async def _judge_and_respond(
    request: Request, handlers: Handlers, body: PostWriteRequest
) -> PostWriteResponse:
    """未通知のパスを判定し、応答の前に接続が切断されていなければ、記録して通知を返す。"""
    served = handlers.registry.served()
    tasks = build_tasks(body.paths, served)
    source_ids = list(dict.fromkeys(task.source for task in tasks))
    with handlers.slots.request("post_write", sources=source_ids, executor="post_write") as record:
        key = SessionKey(body.session_id, body.agent_id or "")
        fresh = set(handlers.notified.filter_new(key, [task.path for task in tasks]))
        judging = asyncio.create_task(
            judge_tasks([task for task in tasks if task.path in fresh], judge=handlers.judges.judge)
        )
        leaving = asyncio.create_task(_wait_disconnected(request))
        try:
            await asyncio.wait((judging, leaving), return_when=asyncio.FIRST_COMPLETED)
            # 判定の完了と同時に届いた切断を、切断の待ちのタスクに受け取らせる
            await asyncio.sleep(0)
            # 呼び出し元が待ちを打ち切った: 通知済みに記録しない
            if leaving.done():
                record.outcome = "cancelled"
                return PostWriteResponse(notices=[], additional_context="")
            outcome = judging.result()
            if outcome.failed:
                record.outcome = "error"
            return build_response(
                key,
                outcome.notices,
                sources=served,
                notified=handlers.notified,
                prompts=handlers.prompts,
            )
        finally:
            await _cancel(judging, leaving)


def build_post_write_router() -> APIRouter:
    """`POST /_admin/post-write` を持つルーターを作る。"""
    router = APIRouter()

    # フックは Origin を送信しないので同一オリジンの確認は掛けない
    @router.post("/_admin/post-write", include_in_schema=False)
    async def post_post_write(
        request: Request,
        handlers: HandlersDep,
        payload: Annotated[YamlObject, Body()],
    ) -> PostWriteResponse:
        body = _validate(payload)
        # 配信元の一覧を読み込んでいる間: 読み込みを待たずに、通知せずに返す
        if handlers.registry.loading:
            return PostWriteResponse(notices=[], additional_context="")
        return await _judge_and_respond(request, handlers, body)

    return router
