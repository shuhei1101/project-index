"""例外から RFC 9457 の problem+json への変換。"""

from __future__ import annotations

import dataclasses
import functools
import importlib
import logging
import operator
import types
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Literal,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import ConfigDict, Field, RootModel, create_model
from pydantic.alias_generators import to_camel
from starlette.exceptions import HTTPException as StarletteHTTPException

from project_index.shared.api_model import ApiModel
from project_index.shared.errors import (
    DecisionNotFoundError,
    DocumentNotFoundError,
    InvalidArgumentError,
    ProjectIndexError,
    RefNotFoundError,
    SourceFileNotFoundError,
    SourceNotServedError,
    UnknownSourceError,
)
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.schema_check import format_path

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)

PROBLEM_TYPE_BASE = "urn:project-index:error:"
PROBLEM_JSON = "application/problem+json"
BAD_REQUEST = 400
NOT_PARSEABLE_PARTS = ("body", "query", "path")
# `ProjectIndexError` の子クラスを定義するモジュール（`problem_errors` が集める前に読み込む）
ERROR_MODULES = (
    "project_index.shared.errors",
    "project_index.shared.commit_errors",
    "project_index.shared.settings",
    "project_index.features.settings.types",
)


class ProblemFieldError(ApiModel):
    """problem+json の `errors[]` の 1 件。"""

    path: str
    reason: str
    fix: str | None = None


class ProblemBase(ApiModel):
    """例外ごとの problem+json の本文のモデルの基底（宣言していない拡張メンバーを断る）。"""

    model_config = ConfigDict(extra="forbid")

    type: str
    title: str
    status: int
    detail: str
    next_steps: list[str] = Field(default=[])


class HttpErrorProblem(ProblemBase):
    """ルートの無いパスなど、`HTTPException` の problem+json の本文。"""

    type: Literal["urn:project-index:error:HttpError"]  # pyright: ignore[reportIncompatibleVariableOverride]


# ルートが 404 の problem+json に加える `missing`・`value` の型
PROBLEM_ROUTE_FIELDS: dict[type[ProjectIndexError], dict[str, object]] = {
    UnknownSourceError: {"missing": Literal["source"], "value": str},
    SourceNotServedError: {"missing": Literal["not_served"], "value": str},
    RefNotFoundError: {"missing": Literal["ref"]},
    DocumentNotFoundError: {"missing": Literal["doc"], "value": str},
    DecisionNotFoundError: {"missing": Literal["doc"], "value": str},
    SourceFileNotFoundError: {"missing": Literal["file"], "value": str},
}


def _field_default(item: dataclasses.Field[object]) -> object:
    """dataclass の項目の既定値を、モデルの項目の既定値にする（無ければ必須）。"""
    if item.default is not dataclasses.MISSING:
        return item.default
    if item.default_factory is not dataclasses.MISSING:
        return Field(default_factory=item.default_factory)
    return ...


@functools.cache
def _problem_dataclass(data_type: type) -> type[ApiModel]:
    """dataclass を、項目の型を本文の型にした camelCase のモデルにする。"""
    hints = get_type_hints(data_type)
    definitions: dict[str, object] = {
        item.name: (_problem_type(hints[item.name]), _field_default(item))
        for item in dataclasses.fields(data_type)
    }
    model = create_model(f"Problem{data_type.__name__}", __base__=ApiModel, **definitions)  # pyright: ignore[reportCallIssue, reportArgumentType, reportUnknownVariableType]
    return cast("type[ApiModel]", model)


def _union(*hints: object) -> object:
    """型を `|` でつないだユニオンの型を返却する。"""
    join = cast("Callable[[object, object], object]", operator.or_)
    return functools.reduce(join, hints)


def _problem_type(hint: object) -> object:
    """例外の項目の型を、problem+json の本文の型にする。"""
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        return _problem_dataclass(hint)
    if hint is Path:
        return str
    origin = get_origin(hint)
    if origin is None or origin is Literal:
        return cast("object", hint)
    arguments = tuple(_problem_type(argument) for argument in get_args(hint))
    if origin in {Union, types.UnionType}:
        return _union(*arguments)
    return types.GenericAlias(cast("type", origin), arguments)


def _has_violations(error_type: type[ProjectIndexError]) -> bool:
    """例外が `violations` を項目か property で持つか（`problem_of` が本文に `errors` を入れる例外）。"""
    field_names = {item.name for item in dataclasses.fields(error_type)}
    return "violations" in field_names or isinstance(
        getattr(error_type, "violations", None), property
    )


@functools.cache
def problem_model(error_type: type[ProjectIndexError]) -> type[ProblemBase]:
    """例外のクラスから、その例外の problem+json の本文のモデルを作る。"""
    hints = get_type_hints(error_type)
    base = {item.name for item in dataclasses.fields(ProjectIndexError)}
    definitions: dict[str, tuple[object, object]] = {
        item.name: (_problem_type(hints[item.name]), _field_default(item))
        for item in dataclasses.fields(error_type)
        if item.name not in base
    }
    if _has_violations(error_type):
        definitions["errors"] = (list[ProblemFieldError] | None, None)
    for name, route_type in PROBLEM_ROUTE_FIELDS.get(error_type, {}).items():
        if name in definitions:
            field_type, default = definitions[name]
            definitions[name] = (_union(field_type, route_type), default)
        else:
            definitions[name] = (_union(route_type, None), None)
    type_value = f"{PROBLEM_TYPE_BASE}{error_type.__name__}"
    definitions["type"] = (Literal[type_value], ...)
    model = create_model(  # pyright: ignore[reportCallIssue, reportUnknownVariableType]
        f"{error_type.__name__}Problem",
        __base__=ProblemBase,
        **definitions,  # pyright: ignore[reportArgumentType]
    )
    return cast("type[ProblemBase]", model)


def _subclasses(error_type: type[ProjectIndexError]) -> list[type[ProjectIndexError]]:
    """例外のクラスを継承した全てのクラスを返却する。"""
    children = error_type.__subclasses__()
    return [*children, *(grandchild for child in children for grandchild in _subclasses(child))]


def problem_errors() -> tuple[type[ProjectIndexError], ...]:
    """失敗の応答のスキーマを作る `ProjectIndexError` の子クラスを、クラス名の順に返却する。"""
    for module in ERROR_MODULES:
        importlib.import_module(module)
    # パッケージの外（テストなど）で定義した子クラスは本文のスキーマに含めない
    package = f"{__name__.split('.', maxsplit=1)[0]}."
    found = {
        error_type
        for error_type in _subclasses(ProjectIndexError)
        if error_type.__module__.startswith(package)
    }
    return tuple(sorted(found, key=lambda error_type: error_type.__name__))


_PROBLEM_MODELS = (
    *(problem_model(error_type) for error_type in problem_errors()),
    HttpErrorProblem,
)


class ProblemDetail(RootModel[Annotated[Union[_PROBLEM_MODELS], Field(discriminator="type")]]):  # noqa: UP007
    """problem+json の本文（例外ごとのモデルを `type` で判別する）。"""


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
