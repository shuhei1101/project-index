"""読み取り API・端末の設定の API・書き込みの API の OpenAPI の作成。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeAliasType, cast, get_args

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
from pydantic import BaseModel, TypeAdapter

from project_index.server.app import include_routers, route_operation_id
from project_index.server.error_handlers import PROBLEM_JSON

if TYPE_CHECKING:
    from collections.abc import Sequence
    from enum import Enum

    from fastapi.routing import RouteContext
    from pydantic import JsonValue
    from pydantic.fields import FieldInfo
    from starlette.routing import BaseRoute

OPENAPI_TITLE = "project-index"
# 全てのルートを OpenAPI に含めるルーターのタグ
CONTRACT_TAGS = ("read", "settings", "write")
# パッケージのバージョンに依らず、契約を壊す変更（ルート・キーの削除、型の変更）のときだけ上げる
OPENAPI_VERSION = "1"
FAILURE_STATUSES = ("4XX", "5XX")
JSON_MEDIA = "application/json"


def is_contract_route(route: BaseRoute) -> bool:
    """ルートを OpenAPI に含めるかを判定する。"""
    if not isinstance(route, APIRoute) or not route.include_in_schema or not route.tags:
        return False
    return route.tags[0] in CONTRACT_TAGS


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


def _property_key(name: str, info: FieldInfo) -> str:
    """フィールドの、検証のモードのスキーマのプロパティのキーを返却する。"""
    if isinstance(info.validation_alias, str):
        return info.validation_alias
    return info.alias or name


def _annotation_models(annotation: object) -> list[type[BaseModel]]:
    """型の注釈が入れ子で参照する pydantic のモデルを返却する。"""
    models: list[type[BaseModel]] = []
    aliases: set[TypeAliasType] = set()
    pending = [annotation]
    while pending:
        current = pending.pop()
        if isinstance(current, type) and issubclass(current, BaseModel):
            models.append(current)
        elif isinstance(current, TypeAliasType):
            # type 文の別名: 自分を参照する別名（YamlObject など）は 1 回だけたどる
            if current not in aliases:
                aliases.add(current)
                pending.append(current.__value__)
        else:
            # list・dict・ユニオン・Annotated の引数をたどる
            pending.extend(get_args(current))
    return models


def _schema_models(
    model_name_map: dict[type[BaseModel] | type[Enum], str],
) -> dict[type[BaseModel], str]:
    """`get_model_name_map` のモデルと、そのフィールドの型が入れ子で参照するモデルを、スキーマの名前と組にする。"""
    # Enum は既定値を持つフィールドを持たない
    models = {model: name for model, name in model_name_map.items() if issubclass(model, BaseModel)}
    pending = list(models)
    while pending:
        for info in pending.pop().model_fields.values():
            for nested in _annotation_models(info.annotation):
                # get_model_name_map に無いモデル（判別子付きユニオンの要素など）はクラス名で載る
                if nested not in models:
                    models[nested] = nested.__name__
                    pending.append(nested)
    return models


def _fill_factory_defaults(
    definitions: dict[str, JsonValue], model_name_map: dict[type[BaseModel] | type[Enum], str]
) -> None:
    """`default_factory` で既定値を持つフィールドのプロパティに、ファクトリーの値を `default` で記載する。"""
    for model, schema_name in _schema_models(model_name_map).items():
        # components.schemas に無いモデル（契約のルートが参照しない入れ子）は変えない
        if schema_name not in definitions:
            continue
        schema = cast("dict[str, JsonValue]", definitions[schema_name])
        properties = cast("dict[str, dict[str, JsonValue]]", schema.get("properties", {}))
        required = cast("list[str]", schema.get("required", []))
        for name, info in model.model_fields.items():
            key = _property_key(name, info)
            prop = properties.get(key)
            # ファクトリーを持たないフィールド・既に記載したもの・必須のものは変えない
            if info.default_factory is None or prop is None or "default" in prop or key in required:
                continue
            # モデルのフィールドは型注釈を必ず持つ
            adapter = TypeAdapter[object](cast("type[object]", info.annotation))
            value = info.get_default(call_default_factory=True)
            prop["default"] = cast(
                "JsonValue", adapter.dump_python(value, mode="json", by_alias=True)
            )


def _component_schemas(routes: Sequence[RouteContext]) -> dict[str, JsonValue]:
    """ルートが参照するモデルのスキーマを、`get_openapi` と同じ手順で作る（`default: null` と既定値を残す）。"""
    fields = get_fields_from_routes(routes)
    model_name_map = get_model_name_map(get_flat_models_from_fields(fields, known_models=set()))
    _, definitions = get_definitions(
        fields=fields, model_name_map=model_name_map, separate_input_output_schemas=False
    )
    result = cast("dict[str, JsonValue]", definitions)
    # get_definitions は default_factory の値を書き出さないため、ファクトリーの値で補う
    _fill_factory_defaults(result, model_name_map)
    return result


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
