"""`POST /_admin/session-start` のルート。"""

from __future__ import annotations

import functools
from typing import Annotated

from fastapi import APIRouter, Body
from pydantic import ValidationError

from project_index.features.session_start.service import start_session
from project_index.features.session_start.types import SessionStartRequest, SessionStartResponse
from project_index.server.deps import HandlersDep
from project_index.shared.errors import ValidationFailedError, Violation
from project_index.shared.json_types import YamlObject


def build_session_start_router() -> APIRouter:
    """`POST /_admin/session-start` を持つルーターを作る。"""
    router = APIRouter()

    # フックは Origin を送信しないので同一オリジンの確認は掛けない
    @router.post("/_admin/session-start", include_in_schema=False)
    async def post_session_start(
        handlers: HandlersDep,
        payload: Annotated[YamlObject, Body()],
    ) -> SessionStartResponse:
        # 既存のハンドラーは本文の検証の失敗を 400 にするため、辞書で受けて自分で検証する
        try:
            request = SessionStartRequest.model_validate(payload)
        except ValidationError as error:
            violations = [
                Violation(path=".".join(str(part) for part in item["loc"]), rule=item["msg"])
                for item in error.errors()
            ]
            raise ValidationFailedError(
                message=f"セッションの開始の入力に違反が {len(violations)} 件あります",
                violations=violations,
            ) from error
        return await handlers.slots.run_docs(
            functools.partial(
                start_session, request, seen=handlers.seen, notified=handlers.notified
            )
        )

    return router
