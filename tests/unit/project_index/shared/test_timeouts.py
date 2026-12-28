from __future__ import annotations

import logging
from importlib import resources
from threading import Thread
from typing import TYPE_CHECKING, cast, get_args

from project_index.shared.timeouts import (
    TimeoutName,
    Timeouts,
    current_timeouts,
    limit_text,
    log_long_wait,
    timeout_limit,
)
from tests.conftest import dig, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest


def test_configure_timeouts(set_timeouts: Callable[..., None]) -> None:
    """差し替えた値を別のスレッドからも取得できる（正常系）。"""
    # 準備
    received: list[int] = []
    set_timeouts(git_sec=90)
    thread = Thread(target=lambda: received.append(current_timeouts().git_sec))
    # 実行
    thread.start()
    thread.join(timeout=10)
    # 検証
    assert received == [90]


def test_current_timeouts_when_not_configured() -> None:
    """設定する前は既定値（正常系）。"""
    # 準備
    schema = load_yaml(
        (resources.files("project_index") / "schemas" / "settings.schema.yaml").read_text(
            encoding="utf-8"
        )
    )
    properties = dig(schema, "properties", "timeouts", "properties")
    names = get_args(cast("object", TimeoutName.__value__))
    # 実行
    result = current_timeouts()
    # 検証
    assert result == Timeouts()
    assert isinstance(properties, dict)
    assert set(Timeouts.model_fields) == set(names) == set(properties)


def test_timeout_limit(set_timeouts: Callable[..., None]) -> None:
    """秒数とキーを返却する（正常系）。"""
    # 準備
    set_timeouts(git_sec=90)
    # 実行
    result = timeout_limit("git_sec")
    # 検証
    assert result == (90, "timeouts.git_sec")


def test_limit_text() -> None:
    """秒数を丸めてキーを添える（正常系）。"""
    # 実行
    rounded = limit_text(3.24, "timeouts.git_sec")
    whole = limit_text(60, "timeouts.git_sec")
    # 検証
    assert rounded == "3.2 秒・設定のキー timeouts.git_sec"
    assert whole == "60 秒・設定のキー timeouts.git_sec"


def test_log_long_wait(caplog: pytest.LogCaptureFixture) -> None:
    """上限の半分を超えた場合のみ記録する（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO, logger="project_index.shared.timeouts")
    # 実行
    log_long_wait("git status", 15, "timeouts.git_sec", 30)
    log_long_wait("git status", 15.1, "timeouts.git_sec", 30)
    # 検証
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "timeouts.git_sec" in messages[0]
    assert "30" in messages[0]
    assert "15.1" in messages[0]
