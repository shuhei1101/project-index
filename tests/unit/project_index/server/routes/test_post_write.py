from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from project_index.features.post_write.types import JudgeFailedError, Notice
from project_index.features.seen.types import SessionKey
from project_index.main import build_handlers
from project_index.server.error_handlers import register_error_handlers
from project_index.server.routes.post_write import build_post_write_router
from project_index.shared.settings import load_settings
from tests.conftest import objects

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable
    from pathlib import Path

    import pytest
    from starlette.types import Message

    from project_index.features.post_write.types import JudgeTask
    from project_index.features.settings.types import SourceEntry, TerminalConfig
    from project_index.server.deps import Handlers
    from project_index.shared.json_types import YamlObject

# 止めた処理の合図と応答を待つ上限の秒数
WAIT_SEC = 30


class FakeJudges:
    """依頼を記録し、決めた関数で答える判定の子プロセスの一式の偽物。"""

    def __init__(self, answer: Callable[[JudgeTask], Awaitable[Notice | None]]) -> None:
        self.asked: list[str] = []
        self._answer = answer

    async def judge(self, task: JudgeTask) -> Notice | None:
        """依頼の相対パスを記録し、決めた関数の答えを返す。"""
        self.asked.append(task.relative)
        return await self._answer(task)


async def _notice(task: JudgeTask) -> Notice:
    """依頼のパスの `add_row` の判定を返す。"""
    return Notice(path=task.path, source=task.source, action="add_row", files_yaml="src/files.yaml")


def _app(handlers: Handlers) -> FastAPI:
    """書き込みの後の通知のルーターだけを載せ、抜けるときに判定の子プロセスを終えるアプリを返す。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        yield
        await handlers.judges.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    register_error_handlers(app)
    app.state.handlers = handlers
    app.include_router(build_post_write_router())
    return app


def _client(handlers: Handlers) -> TestClient:
    """書き込みの後の通知のルーターだけを載せたクライアントを返す。"""
    return TestClient(_app(handlers))


def _with_judges(handlers: Handlers, judges: FakeJudges) -> Handlers:
    """判定の子プロセスの一式を偽物にした配線済みの関数を返す。"""
    return dataclasses.replace(handlers, judges=judges)


async def _call(handlers: Handlers, paths: list[str], leave: asyncio.Event) -> YamlObject:
    """アプリを ASGI で直接呼び、`leave` の合図で切断を届けて、応答の本文を返す。"""
    body = json.dumps({"session_id": "s1", "paths": paths}).encode()
    messages: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]
    sent: list[bytes] = []

    async def receive() -> Message:
        if messages:
            return messages.pop()
        await leave.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(cast("bytes", message.get("body", b"")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/_admin/post-write",
        "raw_path": b"/_admin/post-write",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8786),
    }
    async with asyncio.timeout(WAIT_SEC):
        await _app(handlers)(scope, receive, send)
    return cast("YamlObject", json.loads(b"".join(sent)))


def _record_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """要求を処理した記録の行の本文を返す。"""
    return [r.getMessage() for r in caplog.records if "要求を処理した" in r.getMessage()]


def _handlers(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    *,
    loaded: bool,
) -> tuple[Handlers, Path]:
    """管理用の YAML を持つ配信元 1 つの配線済みの関数と、配信元のフォルダを返す。"""
    config = make_source_dir("sample", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="sample")])
    handlers = build_handlers(terminal, load_settings())
    # 読み込みを済ませない部品は、配信元の一覧が読み込み中のまま
    if loaded:
        handlers.reload_sources(terminal)
    return handlers, config.parent


def test_build_post_write_router(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """本文を検証して通知を返す（正常系）。"""
    # 準備
    handlers, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    body = {"session_id": "s1", "paths": [str(root / "src/a.py")]}
    # 実行
    with _client(handlers) as client:
        response = client.post("/_admin/post-write", json=body)
    # 検証
    assert response.status_code == 200
    assert len(response.json()["notices"]) == 1


def test_build_post_write_router_when_loading(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """読み込み中は通知しない（正常系）。"""
    # 準備
    handlers, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=False)
    client = _client(handlers)
    path = str(root / "src/a.py")
    # 実行
    response = client.post("/_admin/post-write", json={"session_id": "s1", "paths": [path]})
    # 検証
    assert response.status_code == 200
    assert response.json() == {"notices": [], "additional_context": ""}
    assert handlers.notified.take_new(SessionKey("s1", ""), [path]) == [path]


def test_build_post_write_router_when_invalid(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """入力の違反を 422 で返す（異常系）。"""
    # 準備
    handlers, _ = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    client = _client(handlers)
    # 実行
    response = client.post("/_admin/post-write", json={"session_id": "s1", "paths": []})
    # 検証
    body = response.json()
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert any("paths" in item["path"] for item in body["errors"])


def test_build_post_write_router_when_notified(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """通知済みのパスを判定しない（正常系）。"""
    # 準備
    base, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    judges = FakeJudges(_notice)
    handlers = _with_judges(base, judges)
    path = str(root / "src/a.py")
    handlers.notified.take_new(SessionKey("s1", ""), [path])
    # 実行
    response = _client(handlers).post(
        "/_admin/post-write", json={"session_id": "s1", "paths": [path]}
    )
    # 検証
    assert response.status_code == 200
    assert response.json() == {"notices": [], "additional_context": ""}
    assert judges.asked == []


def test_build_post_write_router_when_judge_failed(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """判定に失敗したパスを通知せず、記録の結果を error にする（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    base, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    failed, judged = str(root / "src/a.py"), str(root / "src/u0.py")

    async def answer(task: JudgeTask) -> Notice | None:
        if task.path == failed:
            message = "終了した"
            raise JudgeFailedError(message)
        return await _notice(task)

    handlers = _with_judges(base, FakeJudges(answer))
    # 実行
    response = _client(handlers).post(
        "/_admin/post-write", json={"session_id": "s1", "paths": [failed, judged]}
    )
    # 検証
    body = cast("YamlObject", response.json())
    assert response.status_code == 200
    assert [notice["path"] for notice in objects(body["notices"])] == [judged]
    assert handlers.notified.filter_new(SessionKey("s1", ""), [failed, judged]) == [failed]
    assert len(_record_lines(caplog)) == 1
    assert "outcome=error" in _record_lines(caplog)[0]


def test_build_post_write_router_when_disconnected(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """判定の途中で切断されたら、残りを判定せず、記録しない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    base, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    paths = [str(root / "src/a.py"), str(root / "src/u0.py")]

    async def scenario() -> tuple[YamlObject, list[str]]:
        leave = asyncio.Event()

        async def answer(task: JudgeTask) -> Notice | None:
            # 判定を止めたまま切断する
            leave.set()
            await asyncio.Event().wait()
            return await _notice(task)

        judges = FakeJudges(answer)
        body = await _call(_with_judges(base, judges), paths, leave)
        return body, judges.asked

    # 実行
    body, asked = asyncio.run(scenario())
    # 検証
    assert body == {"notices": [], "additional_context": ""}
    assert asked == ["src/a.py"]
    assert base.notified.filter_new(SessionKey("s1", ""), paths) == paths
    assert len(_record_lines(caplog)) == 1
    assert "outcome=cancelled" in _record_lines(caplog)[0]


def test_build_post_write_router_when_disconnected_on_judged(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """判定の完了と同時に切断されたら、記録しない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    base, root = _handlers(make_source_dir, make_terminal_config, make_entry, loaded=True)
    path = str(root / "src/a.py")

    async def scenario() -> YamlObject:
        leave = asyncio.Event()

        async def answer(task: JudgeTask) -> Notice | None:
            # 切断の待ちが始まってから、返却の直前に合図を出す
            await asyncio.sleep(0.01)
            leave.set()
            return await _notice(task)

        return await _call(_with_judges(base, FakeJudges(answer)), [path], leave)

    # 実行
    body = asyncio.run(scenario())
    # 検証
    assert body == {"notices": [], "additional_context": ""}
    assert base.notified.filter_new(SessionKey("s1", ""), [path]) == [path]
    assert len(_record_lines(caplog)) == 1
    assert "outcome=cancelled" in _record_lines(caplog)[0]
