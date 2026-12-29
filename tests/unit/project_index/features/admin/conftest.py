from __future__ import annotations

import time
from typing import TYPE_CHECKING

from project_index.main import build_handlers
from project_index.shared.settings import load_settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import (
        SourceEntry,
        TerminalConfig,
    )
    from project_index.server.deps import Handlers

RULE_SCHEMA = "title: rule\ntype: object\n"


def admin_handlers(
    make_terminal_config: Callable[..., TerminalConfig], *entries: SourceEntry, **overrides: object
) -> Handlers:
    """端末の設定の行から、部品を本物で配線して配信元を読んだ配線済みの関数を作る。"""
    terminal = make_terminal_config(sources=list(entries), **overrides)
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    wait_checked(handlers)
    return handlers


def wait_checked(handlers: Handlers) -> None:
    """裏の検査とリビジョンの書き出しが済むまで待つ（30 秒を超えたら AssertionError）。"""
    deadline = time.monotonic() + 30
    while handlers.checks.checking or handlers.snapshots.exporting:
        assert time.monotonic() < deadline, "待ち時間の上限を超えた"
        time.sleep(0.05)
