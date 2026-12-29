from __future__ import annotations

import enum
import importlib
import json
import types
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from project_index.server.error_handlers import (
    PROBLEM_TYPE_BASE,
    ProblemBase,
    ProblemDetail,
    problem_errors,
    problem_model,
    problem_of,
    register_error_handlers,
)
from project_index.shared.commit_errors import BaseCommitUnusableError, PushRejectedError
from project_index.shared.errors import (
    DocumentNotFoundError,
    InvalidArgumentError,
    ProjectIndexError,
    ReadOnlyKindError,
    SourceNotReadableError,
    UnknownSourceError,
    ValidationFailedError,
    VersionMismatchError,
    Violation,
)
from project_index.shared.schema_check import schema_violations

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlMapping


class HiddenBody(BaseModel):
    """列の設定の本文の例。"""

    hidden: list[str]


@dataclass(kw_only=True)
class _SnakeError(ProjectIndexError):
    """snake_case のキーを持つ詳細を返す例外。"""

    status: ClassVar[int] = 400
    settings_path: str = "x"
    missing: dict[str, str] = field(default_factory=lambda: {"source_id": "a"})
    candidates: dict[str, list[str]] = field(
        default_factory=lambda: {"tests/test_main": ["rule-auth"]}
    )


def test_register_error_handlers() -> None:
    """ProjectIndexError を problem+json にする（正常系）。"""
    # 準備
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/boom")
    def boom() -> None:
        raise ValidationFailedError(
            message="検査に通りません", violations=[Violation(path="name", rule="必須")]
        )

    client = TestClient(app)
    # 実行
    response = client.post("/boom")
    # 検証
    body = response.json()
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert body["type"] == "urn:project-index:error:ValidationFailedError"
    assert body["errors"] == [{"path": "name", "reason": "必須"}]


def test_register_error_handlers_when_request_invalid() -> None:
    """本文の型の誤りを 400 にする（正常系）。"""
    # 準備
    app = FastAPI()
    register_error_handlers(app)

    @app.put("/columns")
    def columns(body: HiddenBody) -> None:
        return None

    client = TestClient(app)
    # 実行
    response = client.put("/columns", json={"hidden": "x"})
    # 検証
    assert response.status_code == 400
    assert response.json()["errors"][0]["path"] == "hidden"


def test_register_error_handlers_when_http_error() -> None:
    """ルートの無いパスを problem+json の 404 にする（正常系）。"""
    # 準備
    app = FastAPI()
    register_error_handlers(app)
    client = TestClient(app)
    # 実行
    response = client.get("/none")
    # 検証
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == "urn:project-index:error:HttpError"


def test_register_error_handlers_when_http_error_headers() -> None:
    """HTTPException のヘッダーを応答に載せる（正常系）。"""
    # 準備
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/boom")
    def boom() -> None:
        raise HTTPException(status_code=405, headers={"Allow": "GET"})

    client = TestClient(app)
    # 実行
    response = client.post("/boom")
    # 検証
    assert response.status_code == 405
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["allow"] == "GET"


def test_register_error_handlers_when_details_snake() -> None:
    """詳細のキーを camelCase にする（正常系）。"""
    # 準備
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise _SnakeError(message="失敗")

    client = TestClient(app)
    # 実行
    response = client.get("/boom")
    # 検証
    body = response.json()
    assert body["settingsPath"] == "x"
    assert body["missing"] == {"sourceId": "a"}
    assert body["candidates"] == {"tests/test_main": ["rule-auth"]}
    assert "nextSteps" in body
    assert not any("_" in key for key in body)


def test_problem_of() -> None:
    """違反を errors にする（正常系）。"""
    # 準備
    error = InvalidArgumentError(
        message="引数が正しくありません",
        violations=[Violation(path="operations[0].kind", rule="必須です")],
    )
    # 実行
    result = problem_of(error, {"x": 1})
    # 検証
    body = json.loads(bytes(result.body))
    assert body["errors"] == [{"path": "operations[0].kind", "reason": "必須です"}]
    assert body["x"] == 1


def _subclasses(error_type: type[ProjectIndexError]) -> set[type[ProjectIndexError]]:
    """例外のクラスを継承した全てのクラスを返却する。"""
    children = set(error_type.__subclasses__())
    return children.union(*(_subclasses(child) for child in children))


def _defined_errors() -> set[type[ProjectIndexError]]:
    """project-index が定義した `ProjectIndexError` の子クラスを返却する（テストで定義した例外を除く）。"""
    # アプリの全てのモジュールを読み込み、全ての例外を定義する
    importlib.import_module("project_index.server.app")
    return {
        error_type
        for error_type in _subclasses(ProjectIndexError)
        if error_type.__module__.startswith("project_index.")
    }


def _discriminator_values() -> set[str]:
    """`ProblemDetail` の判別子の値（`type`）を返却する。"""
    schema = ProblemDetail.model_json_schema(by_alias=True)
    return set(schema["discriminator"]["mapping"])


OPENAPI_FILE = Path(__file__).parents[4] / "schemas" / "openapi.json"


def _filled(value_type: object) -> object:
    """型に合う値を返却する（配列・辞書は 1 要素、文字列は `writes[0]`）。"""
    origin = get_origin(value_type)
    args = get_args(value_type)
    if origin is list:
        return [_filled(args[0])]
    if origin is dict:
        return {_filled(args[0]): _filled(args[1])}
    if origin is Literal:
        return args[0]
    if origin in {types.UnionType, Union}:
        return _filled(next(arg for arg in args if arg is not type(None)))
    if isinstance(value_type, type) and issubclass(value_type, enum.Enum):
        return next(iter(value_type))
    if isinstance(value_type, type) and is_dataclass(value_type):
        return value_type(**_filled_fields(value_type))
    filled: dict[object, object] = {str: "writes[0]", bool: False, int: 0, float: 0.0}
    return filled[value_type]


def _filled_fields(data_type: type) -> dict[str, object]:
    """既定の値を持たない項目と、配列・辞書の項目に値を入れた引数を返却する。"""
    hints = get_type_hints(data_type)
    return {
        item.name: _filled(hints[item.name])
        for item in fields(data_type)
        if item.init
        and item.name != "message"
        and (
            (item.default is MISSING and item.default_factory is MISSING)
            or get_origin(hints[item.name]) in {list, dict}
        )
    }


def _filled_body(error_type: type[ProjectIndexError]) -> object:
    """配列の項目を 1 要素以上にした例外の problem+json の本文を返却する。"""
    # 項目の型は例外ごとに違うため、引数の型を確かめない呼び出しにする
    data_type: type = error_type
    error = cast("ProjectIndexError", data_type(message="x", **_filled_fields(error_type)))
    return json.loads(bytes(problem_of(error).body))


def _validated(body: object) -> ProblemBase:
    """本文を失敗の応答の本文のモデルで検証し、`type` の例外のモデルを返却する。"""
    return cast("ProblemBase", ProblemDetail.model_validate(body).root)


def test_problem_of_when_model() -> None:
    """本文が失敗の応答の本文のモデルに合う（正常系）。"""
    # 準備
    unknown = UnknownSourceError(message="配信元がありません", source_id="x")
    invalid = InvalidArgumentError(
        message="引数が正しくありません",
        violations=[Violation(path="operations[0].kind", rule="必須です")],
    )
    default_bodies = [_filled_body(error_type) for error_type in problem_errors()]
    # 実行
    unknown_body = json.loads(bytes(problem_of(unknown, {"missing": "source", "value": "x"}).body))
    invalid_body = json.loads(bytes(problem_of(invalid).body))
    # 検証
    unknown_model = _validated(unknown_body)
    invalid_model = _validated(invalid_body)
    default_models = [_validated(body) for body in default_bodies]
    assert type(unknown_model).__name__ == "UnknownSourceErrorProblem"
    assert unknown_model.model_dump(by_alias=True)["missing"] == "source"
    assert unknown_model.model_dump(by_alias=True)["value"] == "x"
    assert invalid_model.model_dump(by_alias=True)["errors"][0]["path"] == "operations[0].kind"
    assert [type(model).__name__ for model in default_models] == [
        f"{error_type.__name__}Problem" for error_type in problem_errors()
    ]


def test_problem_of_when_openapi() -> None:
    """本文が配置した OpenAPI の例外のスキーマに合う（正常系）。"""
    # 準備
    openapi = cast("YamlMapping", json.loads(OPENAPI_FILE.read_text(encoding="utf-8")))
    bodies = {error_type.__name__: _filled_body(error_type) for error_type in problem_errors()}
    # 実行
    failures = {
        name: [violation.rule for violation in _openapi_violations(openapi, name, body)]
        for name, body in bodies.items()
    }
    # 検証
    assert {name: messages for name, messages in failures.items() if messages} == {}
    read_only = cast("dict[str, list[dict[str, str]]]", bodies["ReadOnlyKindError"])
    assert read_only["errors"][0]["path"] == "writes[0]"


def _openapi_violations(openapi: YamlMapping, name: str, body: object) -> list[Violation]:
    """本文を OpenAPI の `{例外名}Problem` のスキーマで検証した違反を返却する。"""
    schema: YamlMapping = {
        "$ref": f"#/components/schemas/{name}Problem",
        "components": openapi["components"],
    }
    return schema_violations(schema, body)


def test_problem_of_when_undeclared_key() -> None:
    """宣言していない拡張メンバーを断る（異常系）。"""
    # 準備
    error = PushRejectedError(message="プッシュを断られました", reason="non-fast-forward")
    body = json.loads(bytes(problem_of(error, {"x": 1}).body))
    # 実行・検証
    with pytest.raises(ValidationError, match="x"):
        ProblemDetail.model_validate(body)


def test_problem_model() -> None:
    """同じ名前のキーを例外ごとの型で宣言する（正常系）。"""
    # 準備
    # 実行
    base = problem_model(BaseCommitUnusableError).model_json_schema(by_alias=True)
    push = problem_model(PushRejectedError).model_json_schema(by_alias=True)
    version = problem_model(VersionMismatchError).model_json_schema(by_alias=True)
    # 検証
    assert base["title"] == "BaseCommitUnusableErrorProblem"
    assert base["properties"]["reason"]["enum"] == ["not_found", "not_ancestor"]
    assert push["properties"]["reason"]["type"] == "string"
    assert {"docId", "current", "diff", "violations", "errors"} <= set(version["properties"])
    assert version["properties"]["type"]["const"] == "urn:project-index:error:VersionMismatchError"


def test_problem_model_when_violations_property() -> None:
    """property の violations を持つ例外に errors を宣言する（正常系）。"""
    # 準備
    # 実行
    schema = problem_model(ReadOnlyKindError).model_json_schema(by_alias=True)
    # 検証
    assert "errors" in schema["properties"]
    assert "violations" not in schema["properties"]
    assert schema["properties"]["errors"]["anyOf"][0]["items"] == {
        "$ref": "#/$defs/ProblemFieldError"
    }


def test_problem_model_when_route_fields() -> None:
    """ルートが加える拡張メンバーを型に含める（正常系）。"""
    # 準備
    model = problem_model(DocumentNotFoundError)
    common = {
        "type": "urn:project-index:error:DocumentNotFoundError",
        "title": "DocumentNotFoundError",
        "status": 404,
        "detail": "文書がありません",
    }
    # 実行
    listed = model.model_validate({**common, "missing": ["doc-1"]})
    route = model.model_validate({**common, "missing": "doc", "value": "doc-1"})
    # 検証
    assert listed.model_dump(by_alias=True)["missing"] == ["doc-1"]
    assert route.model_dump(by_alias=True)["missing"] == "doc"
    assert route.model_dump(by_alias=True)["value"] == "doc-1"


def test_problem_model_when_nested() -> None:
    """入れ子の dataclass を camelCase のモデルにする（正常系）。"""
    # 準備
    # 実行
    schema = problem_model(SourceNotReadableError).model_json_schema(by_alias=True)
    # 検証
    assert schema["properties"]["available"]["items"] == {"$ref": "#/$defs/ProblemSourceAccess"}
    assert "sourceId" in schema["$defs"]["ProblemSourceAccess"]["properties"]


def test_problem_errors() -> None:
    """全ての例外を集める（正常系）。"""
    # 準備
    defined = _defined_errors()
    # 実行
    result = problem_errors()
    # 検証
    assert set(result) == defined
    assert [error_type.__name__ for error_type in result] == sorted(
        error_type.__name__ for error_type in defined
    )
    assert {PROBLEM_TYPE_BASE + error_type.__name__ for error_type in result} <= (
        _discriminator_values()
    )
