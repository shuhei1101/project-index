from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

# FastAPI がルートの引数の注釈を実行時に引くため TYPE_CHECKING へ移さない
from project_index.server.deps import HandlersDep  # noqa: TC001


def test_get_handlers() -> None:
    """アプリに保持した配線済みの関数を返却する（正常系）。"""
    # 準備
    handlers = SimpleNamespace(name="fake")
    received: list[object] = []
    app = FastAPI()
    app.state.handlers = handlers

    @app.get("/probe")
    def probe(handlers: HandlersDep) -> None:
        received.append(handlers)

    client = TestClient(app)
    # 実行
    response = client.get("/probe")
    # 検証
    assert response.status_code == 200
    assert received == [handlers]
    assert received[0] is handlers
