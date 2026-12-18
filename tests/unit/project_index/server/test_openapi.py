from __future__ import annotations

from pathlib import Path
from typing import cast

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel
from starlette.routing import Mount

from project_index.server.openapi import build_openapi, is_contract_route, openapi_json

OPENAPI_FILE = Path(__file__).resolve().parents[4] / "schemas" / "openapi.json"
REGENERATE_COMMAND = (
    'uv run python -c "from project_index.server.openapi import openapi_json; '
    "print(openapi_json(), end='')\" > schemas/openapi.json"
)


def _endpoint() -> None:
    """ルートの例に使用する何もしない関数。"""


def _at(value: object, *keys: str) -> object:
    """OpenAPI の文書の、キーを順にたどった先の値を返却する。"""
    for key in keys:
        value = cast("dict[str, object]", value)[key]
    return value


def _keys(value: object) -> list[str]:
    """OpenAPI の文書の辞書のキーを返却する。"""
    return list(cast("dict[str, object]", value))


def _operations(document: object) -> list[object]:
    """OpenAPI の文書の全ての操作を返却する。"""
    paths = cast("dict[str, dict[str, object]]", _at(document, "paths"))
    return [operation for path_item in paths.values() for operation in path_item.values()]


def _operation_ids(document: object) -> set[object]:
    """OpenAPI の文書の全ての操作の operationId を返却する。"""
    return {_at(operation, "operationId") for operation in _operations(document)}


def _failure_contents(document: object) -> list[object]:
    """全ての操作の 4XX・5XX の応答の content を返却する。"""
    return [
        _at(operation, "responses", status, "content")
        for operation in _operations(document)
        for status in ("4XX", "5XX")
    ]


def _subclasses(model: type[BaseModel]) -> list[type[BaseModel]]:
    """モデルを継承した全てのモデルを返却する。"""
    children = model.__subclasses__()
    return [*children, *(grandchild for child in children for grandchild in _subclasses(child))]


def _project_models(names: set[str]) -> list[type[BaseModel]]:
    """project-index のモデルのうち、名前が OpenAPI の `components.schemas` にあるものを返却する。"""
    return [
        model
        for model in set(_subclasses(BaseModel))
        if model.__module__.startswith("project_index.") and model.__name__ in names
    ]


def _property_key(model: type[BaseModel], name: str) -> str:
    """フィールドの OpenAPI のプロパティのキー（検証の名前）を返却する。"""
    info = model.model_fields[name]
    if isinstance(info.validation_alias, str):
        return info.validation_alias
    return info.alias or name


def _status_codes(document: object) -> set[str]:
    """全ての操作が宣言した応答のステータスコードを返却する。"""
    return {
        status
        for operation in _operations(document)
        for status in _keys(_at(operation, "responses"))
    }


def test_is_contract_route() -> None:
    """読み取り・端末の設定・書き込みのルートを含める（正常系）。"""
    # 準備
    read = APIRouter(tags=["read"])
    read.add_api_route("/sources", _endpoint, methods=["GET"])
    settings = APIRouter(tags=["settings"])
    settings.add_api_route("/settings/sources", _endpoint, methods=["PUT"])
    write = APIRouter(tags=["write"])
    write.add_api_route("/sources/{source}/config/file", _endpoint, methods=["GET"])
    write.add_api_route("/sources/{source}/commits", _endpoint, methods=["POST"])
    routes = [*read.routes, *settings.routes, *write.routes]
    # 実行
    results = [is_contract_route(route) for route in routes]
    # 検証
    assert results == [True, True, True, True]


def test_is_contract_route_when_excluded() -> None:
    """契約に含めないルートを除く（正常系）。"""
    # 準備
    admin = APIRouter()
    admin.add_api_route("/_admin/post-write", _endpoint, methods=["POST"], include_in_schema=False)
    routes = [Mount("/mcp", app=FastAPI()), *admin.routes]
    # 実行
    results = [is_contract_route(route) for route in routes]
    # 検証
    assert results == [False, False]


def test_build_openapi() -> None:
    """契約のルートだけを持つ（正常系）。"""
    # 準備
    expected = {
        "read-list_sources",
        "read-get_source_config",
        "read-list_documents",
        "read-get_document",
        "read-list_decisions",
        "read-get_decision",
        "read-search_words",
        "read-list_refs",
        "read-get_file",
        "settings-get_settings_sources",
        "settings-put_settings_sources",
        "settings-add_settings_source",
        "settings-patch_settings_source",
        "settings-delete_settings_source",
        "write-get_source_config_file",
        "write-commit_documents",
    }
    # 実行
    document = build_openapi()
    # 検証
    assert _operation_ids(document) == expected
    paths = _keys(_at(document, "paths"))
    assert "/sources/{source}/commits" in paths
    assert [path for path in paths if path.startswith("/_admin/")] == []


def test_build_openapi_when_schemas() -> None:
    """応答のモデルの名前と既定値を記載する（正常系）。"""
    # 準備
    names = {
        "SourceConfigResponse",
        "DocumentListResponse",
        "DocumentValueResponse",
        "DecisionListResponse",
        "DecisionResponse",
        "SearchResult",
        "RefsResponse",
        "SettingsSourcesResponse",
        "SettingsSourcesView",
        "SettingsSourcesWriteResponse",
        "SettingsSourceDirectCommit",
        "SourceEntry",
        "SourceDocumentRow",
        "SourceNav",
        "SourceNavTab",
        "SourceNavItem",
        "SourceNavAuto",
        "DocumentCommonKeys",
        "CommitDocumentsBody",
        "CommitDocumentsResponse",
        "ProblemDetail",
    }
    # 実行
    schemas = _at(build_openapi(), "components", "schemas")
    # 検証
    assert names <= set(_keys(schemas))
    assert [name for name in _keys(schemas) if name.endswith(("-Input", "-Output"))] == []
    assert _at(schemas, "SourceDiff", "properties", "ignore_keys", "default") == ["updated"]
    assert _at(schemas, "SourceDecisions", "properties", "folders", "default") == []
    row = _at(schemas, "SourceDocumentRow", "properties")
    assert _at(row, "search", "default") is True
    assert _at(row, "metadata", "default") == {}
    assert _at(row, "body_file", "default") is None
    assert _at(row, "sqlite", "default") is None
    excluded = _at(schemas, "SearchItem", "properties", "excluded")
    assert (_at(excluded, "type"), _at(excluded, "default"), "anyOf" in _keys(excluded)) == (
        "boolean",
        False,
        False,
    )
    count = _at(schemas, "SearchResult", "properties", "excludedCount")
    assert (_at(count, "type"), _at(count, "default"), "anyOf" in _keys(count)) == (
        "integer",
        0,
        False,
    )
    assert _at(schemas, "SourceEntry", "properties", "outside_read", "default") is True


def test_build_openapi_when_factory_defaults() -> None:
    """`default_factory` の既定値を `default` で記載する（正常系）。"""
    # 準備
    lists = [
        ("RefsResponse", "branches"),
        ("RefsResponse", "tags"),
        ("RefsResponse", "commits"),
        ("DocumentListEntry", "tags"),
        ("SourceScope", "read"),
        ("Condition", "values"),
        ("SourceDirectCommit", "write_api_kinds"),
    ]
    dicts = [("DocumentValueResponse", "itemVersions"), ("SourceDirectCommit", "kinds")]
    # 実行
    schemas = _at(build_openapi(), "components", "schemas")
    # 検証
    lacking = [
        f"{model.__name__}.{_property_key(model, name)}"
        for model in _project_models(set(_keys(schemas)))
        for name, info in model.model_fields.items()
        if info.default_factory is not None
        and "default"
        not in _keys(_at(schemas, model.__name__, "properties", _property_key(model, name)))
        and _property_key(model, name)
        not in cast(
            "list[str]", cast("dict[str, object]", _at(schemas, model.__name__)).get("required", [])
        )
    ]
    assert lacking == []
    assert [_at(schemas, schema, "properties", key, "default") for schema, key in lists] == [
        []
    ] * len(lists)
    assert [_at(schemas, schema, "properties", key, "default") for schema, key in dicts] == [
        {}
    ] * len(dicts)


def test_build_openapi_when_direct_commit_keys() -> None:
    """直コミットを呼べる作業場所を要求と応答の実際のキーで記載する（正常系）。"""
    # 準備
    response_keys = ["scope", "kinds", "writeApiKinds", "writeApiConfig"]
    request_keys = ["scope", "kinds", "write_api_kinds", "write_api_config", "on_conflict"]
    # 実行
    schemas = _at(build_openapi(), "components", "schemas")
    # 検証
    row = _at(schemas, "SettingsSourceRow", "properties", "directCommit")
    assert {"$ref": "#/components/schemas/SettingsSourceDirectCommit"} in cast(
        "list[object]", _at(row, "anyOf")
    )
    assert _keys(_at(schemas, "SettingsSourceDirectCommit", "properties")) == response_keys
    assert _keys(_at(schemas, "SourceDirectCommit", "properties")) == request_keys
    default = _at(schemas, "SourceEntry", "properties", "direct_commit", "default")
    assert set(_keys(default)) <= set(request_keys)


def test_build_openapi_when_problem() -> None:
    """失敗の応答を problem+json で記載する（正常系）。"""
    # 準備
    expected = {
        "application/problem+json": {"schema": {"$ref": "#/components/schemas/ProblemDetail"}}
    }
    # 実行
    document = build_openapi()
    # 検証
    contents = _failure_contents(document)
    assert contents == [expected] * len(contents)
    assert "422" not in _status_codes(document)
    assert "HTTPValidationError" not in _keys(_at(document, "components", "schemas"))
    schemas = _at(document, "components", "schemas")
    assert "oneOf" in _keys(_at(schemas, "ProblemDetail"))
    assert _at(schemas, "ProblemDetail", "discriminator", "propertyName") == "type"
    assert _at(schemas, "BaseCommitUnusableErrorProblem", "properties", "reason", "enum") == [
        "not_found",
        "not_ancestor",
    ]
    assert _at(schemas, "PushRejectedErrorProblem", "properties", "reason", "type") == "string"


def test_openapi_json() -> None:
    """配置した OpenAPI と一致する（正常系）。"""
    # 準備
    placed = OPENAPI_FILE.read_text(encoding="utf-8")
    # 実行
    result = openapi_json()
    # 検証
    assert result == placed, (
        f"schemas/openapi.json が実装とずれています。作り直すには: {REGENERATE_COMMAND}"
    )
