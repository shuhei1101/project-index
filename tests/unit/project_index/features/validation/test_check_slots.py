"""検査の枠と、検査の並列の実行の単体テスト。"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from project_index.features.validation.check_slots import (
    CHECK_CONCURRENCY,
    CheckSlots,
    run_parallel,
)

from project_index.shared.deadline import (
    Deadline,
    RequestLimits,
    current_request_limits,
    request_limits,
)
from project_index.shared.errors import WriteDeadlineExceededError

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "timeouts.docs_mcp_write_deadline_sec"


def _deadline(limit_sec: float) -> Deadline:
    """今から数える、本物の時計の期限を作る。"""
    return Deadline(limit_sec=limit_sec, started=time.monotonic(), key=KEY)


class _Running:
    """同時に実行中の数と、その最大を数える。"""

    def __init__(self) -> None:
        self.now = 0
        self.most = 0
        self._lock = threading.Lock()

    def run(self) -> None:
        with self._lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.02)
        with self._lock:
            self.now -= 1


def test_check_slots_hold() -> None:
    """同時に確保する数を枠の数までにする（正常系）。"""
    # 準備
    slots = CheckSlots(2)
    running = _Running()

    def work(_number: int) -> bool:
        with slots.hold(_deadline(30)):
            running.run()
        return True

    # 実行
    with ThreadPoolExecutor(5) as pool:
        finished = list(pool.map(work, range(5)))
    # 検証
    assert running.most == 2
    assert finished == [True, True, True, True, True]


def test_check_slots_hold_when_released_on_error() -> None:
    """例外が出ても枠を解放する（正常系）。"""
    # 準備
    slots = CheckSlots(1)
    entered: list[str] = []

    def fail() -> None:
        with slots.hold(_deadline(30)):
            msg = "NG"
            raise ValueError(msg)

    with pytest.raises(ValueError, match="NG"):
        fail()
    # 実行
    with slots.hold(_deadline(0.5)):
        entered.append("2 回目")
    # 検証
    assert entered == ["2 回目"]


def test_check_slots_hold_when_deadline_passed() -> None:
    """待つ間に期限を過ぎたら、確保せずに止める（異常系）。"""
    # 準備
    slots = CheckSlots(1)
    holding = threading.Event()
    release = threading.Event()
    entered: list[str] = []

    def occupy() -> None:
        with slots.hold(_deadline(30)):
            holding.set()
            release.wait(10)

    def enter() -> None:
        with slots.hold(_deadline(0.1)):
            entered.append("期限の後")

    # 実行・検証
    with ThreadPoolExecutor(1) as pool:
        occupied = pool.submit(occupy)
        holding.wait(10)
        with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
            enter()
        release.set()
        occupied.result(10)
    # 待ちを止めた側が枠を余分に解放も確保もしていない
    with slots.hold(_deadline(0.5)), pytest.raises(WriteDeadlineExceededError):
        enter()
    assert entered == []


def test_check_slots_hold_when_no_deadline() -> None:
    """期限の無い検査は枠を使用しない（正常系）。"""
    # 準備
    slots = CheckSlots(1)
    entered: list[str] = []
    # 実行
    with slots.hold(_deadline(30)), slots.hold(None):
        entered.append("読み取り")
    # 検証
    assert entered == ["読み取り"]


def _delayed(value: str, seconds: float) -> Callable[[], str]:
    """決めた秒数を待ってから値を返却する処理を作る。"""

    def job() -> str:
        time.sleep(seconds)
        return value

    return job


def test_run_parallel() -> None:
    """終わる順によらず、並びの順に返却する（正常系）。"""
    # 準備
    jobs = [_delayed("a", 0.06), _delayed("b", 0.03), _delayed("c", 0)]
    # 実行
    results = run_parallel(jobs)
    # 検証
    assert results == ["a", "b", "c"]


def test_run_parallel_when_context() -> None:
    """呼び出し元の文脈で実行する（正常系）。"""
    # 準備
    limits = RequestLimits(source_load=_deadline(30))
    # 実行
    with request_limits(limits):
        results = run_parallel([current_request_limits, current_request_limits])
    # 検証
    assert results == [limits, limits]


def test_run_parallel_when_error() -> None:
    """例外の後の処理を始めない（異常系）。"""
    # 準備
    started: list[int] = []

    def fail() -> None:
        msg = "最初の例外"
        raise ValueError(msg)

    def record() -> None:
        started.append(1)
        time.sleep(0.05)

    # 実行・検証
    with pytest.raises(ValueError, match="最初の例外"):
        run_parallel([fail, *[record] * (CHECK_CONCURRENCY * 3 - 1)])
    assert len(started) < CHECK_CONCURRENCY * 3 - 1
