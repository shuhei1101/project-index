from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from starlette.routing import Mount

from project_index.server.openapi import build_openapi, is_contract_route, openapi_json

OPENAPI_FILE = Path(__file__).resolve().parents[4] / "schemas" / "openapi.json"
REGENERATE_COMMAND = (
    'uv run python -c "from project_index.server.openapi import openapi_json; '
    "print(openapi_json(), end='')\" > schemas/openapi.json"
)


def _endpoint() -> None:
    """ルートの例に使用する何もしない関数。"""


def _routes(app: FastAPI) -> list[Any]:
    """ルーターを登録したアプリのルートを、Mount を除いて登録の順に返却する。"""
    return [route for route in app.routes if not isinstance(route, Mount)]


def _app_with(router: APIRouter) -> FastAPI:
    """1 つのルーターだけを登録したアプリを作る。"""
    app = FastAPI()
    app.include_router(router)
    return app


def _operations(document: dict[str, Any]) -> list[dict[str, Any]]:
    """OpenAPI の文書の全ての操作を返却する。"""
    return [
        operation
        for path_item in document["paths"].values()
        for operation in path_item.values()
    ]


def _operation_ids(document: dict[str, Any]) -> set[str]:
    """OpenAPI の文書の全ての操作の operationId を返却する。"""
    return {operation["operationId"] for operation in _operations(document)}


def _failure_contents(document: dict[str, Any]) -> list[dict[str, Any]]:
    """全ての操作の 4XX・5XX の応答の content を返却する。"""
    return [
        operation["responses"][status]["content"]
        for operation in _operations(document)
        for status in ("4XX", "5XX")
    ]


def _status_codes(document: dict[str, Any]) -> set[str]:
    """全ての操作が宣言した応答のステータスコードを返却する。"""
    return {status for operation in _operations(document) for status in operation["responses"]}


def test_is_contract_route() -> None:
    """読み取り・端末の設定・書き込みの GET のルートを含める（正常系）。"""
    # 準備
    read = APIRouter(tags=["read"])
    read.add_api_route("/sources", _endpoint, methods=["GET"])
    settings = APIRouter(tags=["settings"])
    settings.add_api_route("/settings/sources", _endpoint, methods=["PUT"])
    write = APIRouter(tags=["write"])
    write.add_api_route("/sources/{source}/config/file", _endpoint, methods=["GET"])
    routes = [
        *_routes(_app_with(read))[-1:],
        *_routes(_app_with(settings))[-1:],
        *_routes(_app_with(write))[-1:],
    ]
    # 実行
    results = [is_contract_route(route) for route in routes]
    # 検証
    assert results == [True, True, True]


def test_is_contract_route_when_excluded() -> None:
    """契約に含めないルートを除く（正常系）。"""
    # 準備
    write = APIRouter(tags=["write"])
    write.add_api_route("/sources/{source}/commits", _endpoint, methods=["POST"])
    admin = APIRouter()
    admin.add_api_route("/_admin/post-write", _endpoint, methods=["POST"], include_in_schema=False)
    routes = [
        *_routes(_app_with(write))[-1:],
        Mount("/mcp", app=FastAPI()),
        *_routes(_app_with(admin))[-1:],
    ]
    # 実行
    results = [is_contract_route(route) for route in routes]
    # 検証
    assert results == [False, False, False]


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
        "settings-get_settings_sources",
        "settings-put_settings_sources",
        "settings-add_settings_source",
        "settings-patch_settings_source",
        "settings-delete_settings_source",
        "write-get_source_config_file",
    }
    # 実行
    document = build_openapi()
    # 検証
    assert _operation_ids(document) == expected
    assert "/sources/{source}/commits" not in document["paths"]
    assert [path for path in document["paths"] if path.startswith("/_admin/")] == []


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
        "SourceEntry",
        "SourceDocumentRow",
        "SourceNav",
        "SourceNavTab",
        "SourceNavItem",
        "SourceNavAuto",
        "DocumentCommonKeys",
        "ProblemDetail",
    }
    # 実行
    schemas = build_openapi()["components"]["schemas"]
    # 検証
    assert names <= set(schemas)
    assert [name for name in schemas if name.endswith(("-Input", "-Output"))] == []
    assert schemas["SourceDiff"]["properties"]["ignore_keys"]["default"] == ["updated"]
    assert schemas["SourceDecisions"]["properties"]["folders"]["default"] == []
    row = schemas["SourceDocumentRow"]["properties"]
    assert row["search"]["default"] is True
    assert row["metadata"]["default"] == {}
    assert row["body_file"]["default"] is None
    assert row["sqlite"]["default"] is None
    excluded = schemas["SearchItem"]["properties"]["excluded"]
    assert (excluded["type"], excluded["default"], "anyOf" in excluded) == ("boolean", False, False)
    count = schemas["SearchResult"]["properties"]["excludedCount"]
    assert (count["type"], count["default"], "anyOf" in count) == ("integer", 0, False)
    assert schemas["SourceEntry"]["properties"]["outsideRead"]["default"] is True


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
    assert "HTTPValidationError" not in document["components"]["schemas"]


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
