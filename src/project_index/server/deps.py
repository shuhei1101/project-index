"""ルートが配線済みの関数を受け取る依存の注入。"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, Request

from project_index.main import Handlers


def get_handlers(request: Request) -> Handlers:
    """アプリの組み立てが `app.state.handlers` に入れた配線済みの関数を返却する。"""
    # `app.state` の値は `Any` のため、型を決めるのはこの関数だけにする
    return cast("Handlers", request.app.state.handlers)


type HandlersDep = Annotated[Handlers, Depends(get_handlers)]
