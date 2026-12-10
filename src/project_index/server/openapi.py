"""読み取り API・端末の設定の API の OpenAPI の作成。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

from fastapi import FastAPI

# get_definitions などは get_openapi がスキーマを作る関数で、fastapi.openapi.utils が読み込んで持つ
from fastapi.openapi.utils import (
    get_definitions,  # pyright: ignore[reportPrivateImportUsage]
    get_fields_from_routes,
    get_flat_models_from_fields,  # pyright: ignore[reportPrivateImportUsage]
    get_model_name_map,  # pyright: ignore[reportPrivateImportUsage]
    get_openapi,
)
from fastapi.routing import APIRoute, iter_route_contexts

from project_index.server.app import include_routers, route_operation_id
from project_index.server.error_handlers import PROBLEM_JSON

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi.routing import RouteContext
    from pydantic import JsonValue
    from starlette.routing import BaseRoute

OPENAPI_TITLE = "project-index"
# 全てのルートを OpenAPI に含めるルーターのタグ
CONTRACT_TAGS = ("read", "settings")
# パッケージのバージョンに依らず、契約を壊す変更（ルート・キーの削除、型の変更）のときだけ上げる
OPENAPI_VERSION = "1"
FAILURE_STATUSES = ("4XX", "5XX")
JSON_MEDIA = "application/json"


def is_contract_route(route: BaseRoute) -> bool:
    """ルートを OpenAPI に含めるかを判定する。"""
    if not isinstance(route, APIRoute) or not route.include_in_schema or not route.tags:
        return False
    tag = route.tags[0]
    # 書き込みの API は配信元の設定の原本の取得（GET）だけを含める
    return tag in CONTRACT_TAGS or (tag == "write" and route.methods == {"GET"})


def _move_failures_to_problem(document: dict[str, JsonValue]) -> None:
    """各操作の失敗の応答の本文を `application/json` から problem+json へ移す。"""
    paths = cast(
        "dict[str, dict[str, dict[str, dict[str, dict[str, dict[str, JsonValue]]]]]]",
        document["paths"],
    )
    for path_item in paths.values():
        for operation in path_item.values():
            for status in FAILURE_STATUSES:
                content = operation["responses"][status]["content"]
                content[PROBLEM_JSON] = content.pop(JSON_MEDIA)


def _component_schemas(routes: Sequence[RouteContext]) -> dict[str, JsonValue]:
    """ルートが参照するモデルのスキーマを、`get_openapi` と同じ手順で作る（`default: null` を残す）。"""
    fields = get_fields_from_routes(routes)
    model_name_map = get_model_name_map(get_flat_models_from_fields(fields, known_models=set()))
    _, definitions = get_definitions(
        fields=fields, model_name_map=model_name_map, separate_input_output_schemas=False
    )
    return cast("dict[str, JsonValue]", definitions)


def build_openapi() -> dict[str, JsonValue]:
    """配線済みの関数を持たないアプリにルーターを登録し、契約のルートだけの OpenAPI を作る。"""
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        generate_unique_id_function=route_operation_id,
    )
    include_routers(app)
    # include したルーターは app.routes に展開されないため、ルートごとに展開して判定する
    routes = [
        context
        for context in iter_route_contexts(app.routes)
        if is_contract_route(context.original_route)
    ]
    document = cast(
        "dict[str, JsonValue]",
        get_openapi(
            title=OPENAPI_TITLE,
            version=OPENAPI_VERSION,
            routes=routes,
            separate_input_output_schemas=False,
        ),
    )
    # get_openapi は None の値を書き出さず `default: null` が削除されるため、モデルのスキーマを差し替える
    components = cast("dict[str, dict[str, JsonValue]]", document["components"])
    definitions = _component_schemas(routes)
    components["schemas"] = {
        name: definitions.get(name, schema) for name, schema in components["schemas"].items()
    }
    _move_failures_to_problem(document)
    return document


def openapi_json() -> str:
    """OpenAPI を、配置するファイルの内容（キーの順を保ち 2 つの空白で字下げした JSON と末尾の改行）にする。"""
    return json.dumps(build_openapi(), ensure_ascii=False, indent=2) + "\n"
