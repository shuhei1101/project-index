"""指定した秒数だけ待つツールを持つ、索引のサーバーと同じ構成の MCP サーバー。

使い方: python server.py {ポート} {記録のファイル}
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer

PORT = int(sys.argv[1])
LOG = Path(sys.argv[2])
mcp = MCPServer("waiter")


def record(event: str, **values: object) -> None:
    line = {"at": datetime.now(UTC).isoformat(), "event": event, **values}
    with LOG.open("a", encoding="utf-8") as file:
        file.write(json.dumps(line, ensure_ascii=False) + "\n")


@mcp.tool()
async def wait_seconds(label: str, seconds: int) -> str:
    """Wait for the given seconds, then return the label."""
    await asyncio.sleep(seconds)
    return f"done {label}"


class RecordCalls:
    """`tools/call` の受信・切断・応答の送信を、受信からの秒数つきで記録する。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        messages = []
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] == "http.disconnect" or not message.get("more_body"):
                break
        body = b"".join(item.get("body", b"") for item in messages)
        data = json.loads(body) if body.startswith(b"{") else {}
        if data.get("method") != "tools/call":
            if data.get("method"):
                record("request", method=data["method"])
            await self._replay(scope, messages, receive, send)
            return
        label = data["params"]["arguments"].get("label")
        started = time.monotonic()
        record("received", label=label)
        answered = False
        gone = asyncio.Event()

        async def watch() -> None:
            # 本文の後に届くのは切断のみ
            await receive()
            gone.set()
            if not answered:
                record("disconnected", label=label, elapsed=round(time.monotonic() - started, 2))

        async def later():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def sending(message) -> None:
            nonlocal answered
            if message["type"] == "http.response.start" and not gone.is_set():
                answered = True
                elapsed = round(time.monotonic() - started, 2)
                record("responded", label=label, elapsed=elapsed, status=message["status"])
            await send(message)

        watcher = asyncio.create_task(watch())
        try:
            await self._replay(scope, messages, later, sending)
        finally:
            watcher.cancel()

    async def _replay(self, scope, messages, receive, send) -> None:
        rest = list(messages)

        async def replayed():
            return rest.pop(0) if rest else await receive()

        await self.app(scope, replayed, send)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    async with mcp.session_manager.run():
        yield


inner = mcp.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True)
app = FastAPI(lifespan=lifespan)
app.mount("/mcp", inner)
uvicorn.run(RecordCalls(app), host="127.0.0.1", port=PORT, log_level="warning")
