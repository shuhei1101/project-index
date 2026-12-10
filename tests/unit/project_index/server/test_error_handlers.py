from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import ClassVar

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from project_index.server.error_handlers import ProblemDetail, problem_of, register_error_handlers
from project_index.shared.errors import (
    InvalidArgumentError,
    ProjectIndexError,
    UnknownSourceError,
    ValidationFailedError,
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


def test_problem_of_when_model() -> None:
    """本文が失敗の応答の本文のモデルに合う（正常系）。"""
    # 準備
    unknown = UnknownSourceError(message="配信元がありません", source_id="x")
    invalid = InvalidArgumentError(
        message="引数が正しくありません",
        violations=[Violation(path="operations[0].kind", rule="必須です")],
    )
    # 実行
    unknown_body = json.loads(bytes(problem_of(unknown, {"missing": "source", "value": "x"}).body))
    invalid_body = json.loads(bytes(problem_of(invalid).body))
    # 検証
    unknown_model = ProblemDetail.model_validate(unknown_body)
    invalid_model = ProblemDetail.model_validate(invalid_body)
    assert unknown_model.missing == "source"
    assert unknown_model.value == "x"
    assert invalid_model.errors is not None
    assert invalid_model.errors[0].path == "operations[0].kind"
