from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from typing import ClassVar, cast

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
    KindNotServedError,
    ProjectIndexError,
    SourceNotReadableError,
    UnknownSourceError,
    ValidationFailedError,
    VersionMismatchError,
    Violation,
)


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


# 既定の値を持たない項目を持つ例外は、項目の値を指定して作る
REQUIRED_ERRORS: dict[type[ProjectIndexError], ProjectIndexError] = {
    KindNotServedError: KindNotServedError(message="x", kind="rules"),
}


def _default_body(error_type: type[ProjectIndexError]) -> object:
    """例外を既定の値（既定の値を持たない項目を持つ例外は `REQUIRED_ERRORS`）で作った problem+json の本文を返却する。"""
    error = REQUIRED_ERRORS.get(error_type) or error_type(message="x")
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
    default_bodies = [_default_body(error_type) for error_type in problem_errors()]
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
