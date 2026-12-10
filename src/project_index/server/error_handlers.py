"""例外から RFC 9457 の problem+json への変換。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import ConfigDict, Field
from pydantic.alias_generators import to_camel
from starlette.exceptions import HTTPException as StarletteHTTPException

from project_index.shared.api_model import ApiModel
from project_index.shared.errors import InvalidArgumentError, ProjectIndexError
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.schema_check import format_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)

PROBLEM_TYPE_BASE = "urn:project-index:error:"
PROBLEM_JSON = "application/problem+json"
BAD_REQUEST = 400
NOT_PARSEABLE_PARTS = ("body", "query", "path")


class ProblemFieldError(ApiModel):
    """problem+json の `errors[]` の 1 件。"""

    path: str
    reason: str
    fix: str | None = None


class ProblemDetail(ApiModel):
    """problem+json の本文のキー（例外ごとの `details()` のキーも持つ）。"""

    model_config = ConfigDict(extra="allow")

    type: str
    title: str
    status: int
    detail: str
    next_steps: list[str] = Field(default=[])
    errors: list[ProblemFieldError] | None = None
    missing: Literal["source", "not_served", "ref", "doc"] | None = None
    value: str | None = None
    argument: str | None = None
    disabled: bool | None = None
    current: str | None = None


PROBLEM_RESPONSES: dict[int | str, dict[str, object]] = {
    "4XX": {"model": ProblemDetail, "description": "要求の誤り（problem+json）"},
    "5XX": {"model": ProblemDetail, "description": "サーバーの失敗（problem+json）"},
}


def _camelize(value: object) -> object:
    """入れ子のキーを camelCase にする（値が全て配列の辞書は文書の ID などの索引なのでキーを保つ）。"""
    if is_dict(value):
        keep = bool(value) and all(is_list(item) for item in value.values())
        return {
            (key if keep else to_camel(str(key))): _camelize(item) for key, item in value.items()
        }
    if is_list(value):
        return [_camelize(item) for item in value]
    return value


def _problem(
    name: str,
    status: int,
    detail: str,
    extra: dict[str, object],
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """problem+json の応答を作る。"""
    body = {
        "type": f"{PROBLEM_TYPE_BASE}{name}",
        "title": name,
        "status": status,
        "detail": detail,
        **extra,
    }
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)


def problem_of(
    error: ProjectIndexError, fields: Mapping[str, object] | None = None
) -> JSONResponse:
    """`ProjectIndexError` を problem+json の応答にする（`fields` は本文に足す値）。"""
    extra: dict[str, object] = {
        "nextSteps": error.next_steps,
        **{to_camel(key): _camelize(value) for key, value in error.details().items()},
    }
    violations = getattr(error, "violations", None)
    if violations:
        extra["errors"] = [
            {"path": item.path, "reason": item.rule, **({"fix": item.fix} if item.fix else {})}
            for item in violations
        ]
    return _problem(error.name, error.status, error.message, {**extra, **(fields or {})})


def register_error_handlers(app: FastAPI) -> None:
    """読み取り API・端末の設定の API の例外を RFC 9457 の problem+json にするハンドラを登録する。"""

    @app.exception_handler(ProjectIndexError)
    async def project_index_error(request: Request, error: Exception) -> Response:
        if not isinstance(error, ProjectIndexError):
            raise error
        return problem_of(error)

    @app.exception_handler(RequestValidationError)
    async def request_invalid(request: Request, error: Exception) -> Response:
        if not isinstance(error, RequestValidationError):
            raise error
        errors = [
            {
                "path": format_path(
                    part
                    for index, part in enumerate(item["loc"])
                    if not (index == 0 and part in NOT_PARSEABLE_PARTS)
                ),
                "reason": item["msg"],
            }
            for item in error.errors()
        ]
        return _problem(
            InvalidArgumentError.__name__,
            BAD_REQUEST,
            f"引数が正しくありません: {len(errors)} 件",
            {"nextSteps": [], "errors": errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: Exception) -> Response:
        if not isinstance(error, StarletteHTTPException):
            raise error
        # 例外のヘッダー（405 の `Allow` など）は応答に載せる
        return _problem(
            "HttpError",
            error.status_code,
            str(error.detail),
            {"nextSteps": []},
            headers=error.headers,
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, error: Exception) -> Response:
        logger.error(
            "要求の処理に失敗した（%s・%s・%s）",
            request.method,
            request.url.path,
            error,
            exc_info=error,
        )
        return PlainTextResponse("Internal Server Error", status_code=500)
