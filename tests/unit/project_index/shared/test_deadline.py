from __future__ import annotations

from threading import Thread
from typing import TYPE_CHECKING

import pytest

from project_index.shared.deadline import (
    Deadline,
    RequestLimits,
    current_request_limits,
    request_limits,
    source_load_deadline,
    start_deadline,
    stop_limits,
    wait_limit,
)
from project_index.shared.errors import WriteDeadlineExceededError

if TYPE_CHECKING:
    from collections.abc import Callable


def _clock(now: float) -> Callable[[], float]:
    """いつも `now` を返す時計。"""
    return lambda: now


def test_deadline_remaining() -> None:
    """期限の前（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(20)
    )
    # 実行
    result = deadline.remaining()
    # 検証
    assert result == 22


def test_deadline_remaining_when_passed() -> None:
    """期限の後（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(50)
    )
    # 実行
    result = deadline.remaining()
    # 検証
    assert result == 0


def test_deadline_cap() -> None:
    """残りの時間で切る（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(20)
    )
    # 実行
    long_cap = deadline.cap(30)
    short_cap = deadline.cap(5)
    # 検証
    assert long_cap == 22
    assert short_cap == 5


def test_deadline_check() -> None:
    """期限の前は送らない（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(20)
    )
    # 実行・検証
    deadline.check()


def test_deadline_check_when_passed() -> None:
    """期限の後（異常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(43)
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限") as exc_info:
        deadline.check()
    assert exc_info.value.deadline_sec == 32
    assert exc_info.value.elapsed_sec == 33
    assert "32 秒・設定のキー timeouts.docs_mcp_write_deadline_sec" in str(exc_info.value)


def test_deadline_exceeded(caplog: pytest.LogCaptureFixture) -> None:
    """次の手順と経過した秒数を持つ例外を作り、ログに残す（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_write_deadline_sec", clock=_clock(43)
    )
    # 実行
    result = deadline.exceeded("時間を置いてから再実行してください")
    # 検証
    assert isinstance(result, WriteDeadlineExceededError)
    assert result.deadline_sec == 32
    assert result.elapsed_sec == 33
    assert result.limit_key == "timeouts.docs_mcp_write_deadline_sec"
    assert "timeouts.docs_mcp_write_deadline_sec" in result.message
    assert result.next_steps == ["時間を置いてから再実行してください"]
    assert [record.getMessage() for record in caplog.records] == [
        "書き込みの期限を超えた（32 秒・設定のキー timeouts.docs_mcp_write_deadline_sec・経過 33 秒）"
    ]


def _limits(respond_remaining: float | None = None) -> RequestLimits:
    """応答の上限までの残りの時間を決めた、要求の待ちの上限を作る（時計は 0 のまま進まない）。"""
    respond_by = (
        None
        if respond_remaining is None
        else Deadline(
            limit_sec=respond_remaining,
            started=0,
            key="timeouts.docs_mcp_response_sec",
            clock=_clock(0),
        )
    )
    return RequestLimits(source_load=start_deadline("source_load_sec"), respond_by=respond_by)


def test_deadline_limited() -> None:
    """短い方の秒数とキーを返却する（正常系）。"""
    # 準備
    deadline = Deadline(
        limit_sec=32, started=10, key="timeouts.docs_mcp_response_sec", clock=_clock(20)
    )
    # 実行
    longer = deadline.limited(60, "timeouts.git_sec")
    shorter = deadline.limited(10, "timeouts.git_sec")
    # 検証
    assert longer == (22, "timeouts.docs_mcp_response_sec")
    assert shorter == (10, "timeouts.git_sec")


def test_start_deadline(set_timeouts: Callable[..., None]) -> None:
    """設定の値とキーを持つ期限を作る（正常系）。"""
    # 準備
    set_timeouts(docs_mcp_response_sec=90)
    # 実行
    result = start_deadline("docs_mcp_response_sec", started=10)
    # 検証
    assert result.limit_sec == 90
    assert result.key == "timeouts.docs_mcp_response_sec"
    assert result.started == 10


def test_request_limits() -> None:
    """範囲の中のみで値を取得できる（正常系）。"""
    # 準備
    limits = _limits()
    observed: list[RequestLimits | None] = []
    thread = Thread(target=lambda: observed.append(current_request_limits()))
    # 実行
    with request_limits(limits):
        observed.append(current_request_limits())
        with request_limits(None):
            observed.append(current_request_limits())
        thread.start()
        thread.join(timeout=10)
    observed.append(current_request_limits())
    # 検証
    assert observed == [limits, None, None, None]


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        pytest.param(None, (60, "timeouts.git_sec"), id="outside"),
        pytest.param(_limits(5), (2, "timeouts.docs_mcp_response_sec"), id="5_sec_left"),
        pytest.param(_limits(1), (0, "timeouts.docs_mcp_response_sec"), id="1_sec_left"),
    ],
)
def test_wait_limit(limits: RequestLimits | None, expected: tuple[float, str]) -> None:
    """応答の上限の残りから、終了の処理の時間を差し引く（正常系）。"""
    # 実行
    with request_limits(limits):
        result = wait_limit(60, "timeouts.git_sec")
    # 検証
    assert result == expected


def test_source_load_deadline() -> None:
    """要求の期限を優先する（正常系）。"""
    # 準備
    limits = _limits()
    # 実行
    with request_limits(limits):
        inside = source_load_deadline()
    outside = source_load_deadline()
    # 検証
    assert inside is limits.source_load
    assert outside is not limits.source_load
    assert outside.key == "timeouts.source_load_sec"


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        pytest.param(None, (10, 10), id="outside"),
        pytest.param(_limits(60), (10, 1), id="60_sec_left"),
        pytest.param(_limits(6), (5, 1), id="6_sec_left"),
        pytest.param(_limits(3), (2, 1), id="3_sec_left"),
        pytest.param(_limits(0), (2, 1), id="0_sec_left"),
    ],
)
def test_stop_limits(
    set_timeouts: Callable[..., None], limits: RequestLimits | None, expected: tuple[float, float]
) -> None:
    """要求の中では、残りの時間に収めて最小の猶予を確保する（正常系）。"""
    # 準備
    set_timeouts(process_stop_sec=10)
    # 実行
    with request_limits(limits):
        result = stop_limits()
    # 検証
    assert result == expected
