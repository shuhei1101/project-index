import logging
import threading
import time
from typing import TYPE_CHECKING, override

import pytest

from project_index.features.sources import retry_queue as retry_queue_module
from project_index.features.sources.retry_queue import RetryQueue

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

# 裏のスレッドの動きを待つ上限の秒数
WAIT_SEC = 10
# 再試行の最初の間隔の秒数
FIRST_SEC = 0.02
# 呼ばれないことを確かめるときに待つ秒数（最初の間隔の 3 倍より長い）
QUIET_SEC = 0.1


class _Runs:
    """呼ばれた行の位置と時刻を記録し、決めた結果を順に返却する再試行の処理の偽物。"""

    def __init__(self, results: list[bool | Exception]) -> None:
        self.calls: list[int] = []
        self.times: list[float] = []
        self._results = list(results)
        self._called = threading.Condition()

    def __call__(self, index: int) -> bool:
        with self._called:
            self.calls.append(index)
            self.times.append(time.monotonic())
            result = self._results.pop(0) if self._results else False
            self._called.notify_all()
        if isinstance(result, Exception):
            raise result
        return result

    def wait(self, count: int) -> None:
        """`count` 回呼ばれるまで待つ。"""
        with self._called:
            assert self._called.wait_for(lambda: len(self.calls) >= count, timeout=WAIT_SEC)


class _HeldRuns(_Runs):
    """1 回目の呼び出しのみ、再開の合図まで止まる再試行の処理の偽物。"""

    def __init__(self, results: list[bool | Exception]) -> None:
        super().__init__(results)
        self.started = threading.Event()
        self.resume = threading.Event()

    @override
    def __call__(self, index: int) -> bool:
        result = super().__call__(index)
        if not self.started.is_set():
            self.started.set()
            self.resume.wait(timeout=WAIT_SEC)
        return result


@pytest.fixture(autouse=True)
def _short_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """再試行の間隔を短い値に差し替える。"""
    monkeypatch.setattr(retry_queue_module, "RETRY_FIRST_SEC", FIRST_SEC)


@pytest.fixture
def _no_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    """間隔に掛ける乱数を 1.0 に固定する。"""
    monkeypatch.setattr(retry_queue_module, "RETRY_JITTER_MIN", 1.0)


@pytest.fixture
def make_queue() -> Generator[Callable[[Callable[[int], bool]], RetryQueue]]:
    """待ち行列を作る関数を返し、テストの後に裏のスレッドを終える。"""
    created: list[RetryQueue] = []

    def _make(run: Callable[[int], bool]) -> RetryQueue:
        queue = RetryQueue(run)
        created.append(queue)
        return queue

    yield _make
    for queue in created:
        queue.stop()


def test_retry_queue_add(make_queue: Callable[..., RetryQueue]) -> None:
    """間隔を空けて実行し、続けない結果で対象から除外する（正常系）。"""
    # 準備
    runs = _Runs([False])
    queue = make_queue(runs)
    # 実行
    started = time.monotonic()
    queue.add(0)
    runs.wait(1)
    time.sleep(QUIET_SEC)
    # 検証
    assert runs.calls == [0]
    assert runs.times[0] - started >= 0.016


@pytest.mark.usefixtures("_no_jitter")
def test_retry_queue_add_when_continued(
    make_queue: Callable[..., RetryQueue], monkeypatch: pytest.MonkeyPatch
) -> None:
    """続ける結果で間隔を 2 倍にし、上限で止める（正常系）。"""
    # 準備
    monkeypatch.setattr(retry_queue_module, "RETRY_MAX_SEC", 0.05)
    runs = _Runs([True, True, True, True, False])
    queue = make_queue(runs)
    # 実行
    started = time.monotonic()
    queue.add(0)
    runs.wait(5)
    time.sleep(QUIET_SEC)
    # 検証
    assert runs.calls == [0, 0, 0, 0, 0]
    assert runs.times[0] - started >= 0.02
    assert runs.times[1] - runs.times[0] >= 0.04
    assert runs.times[2] - runs.times[1] >= 0.05
    assert runs.times[3] - runs.times[2] >= 0.05
    assert runs.times[4] - runs.times[3] >= 0.05


def test_retry_queue_add_when_two_rows(make_queue: Callable[..., RetryQueue]) -> None:
    """2 行を同時に実行しない（正常系）。"""
    # 準備
    runs = _HeldRuns([False, False])
    queue = make_queue(runs)
    # 実行
    queue.add(0)
    assert runs.started.wait(timeout=WAIT_SEC)
    queue.add(1)
    time.sleep(QUIET_SEC)
    before = list(runs.calls)
    runs.resume.set()
    runs.wait(2)
    # 検証
    assert before == [0]
    assert runs.calls == [0, 1]


def test_retry_queue_add_when_run_failed(
    make_queue: Callable[..., RetryQueue], caplog: pytest.LogCaptureFixture
) -> None:
    """再試行の処理の例外でスレッドを止めない（異常系）。"""
    # 準備
    runs = _Runs([RuntimeError("boom"), False])
    queue = make_queue(runs)
    # 実行
    queue.add(0)
    runs.wait(2)
    time.sleep(QUIET_SEC)
    # 検証
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert runs.calls == [0, 0]


@pytest.mark.usefixtures("_no_jitter")
def test_retry_queue_add_when_running(make_queue: Callable[..., RetryQueue]) -> None:
    """実行中に追加した行を、続けない結果の後も再試行する（正常系）。"""
    # 準備
    runs = _HeldRuns([False, False])
    queue = make_queue(runs)
    queue.add(0)
    assert runs.started.wait(timeout=WAIT_SEC)
    # 実行
    added = time.monotonic()
    queue.add(0)
    runs.resume.set()
    runs.wait(2)
    time.sleep(QUIET_SEC)
    # 検証
    assert runs.calls == [0, 0]
    assert runs.times[1] - added >= FIRST_SEC


def test_retry_queue_replace(make_queue: Callable[..., RetryQueue]) -> None:
    """待っている再試行を取り消す（正常系）。"""
    # 準備
    runs = _HeldRuns([False, False, False])
    queue = make_queue(runs)
    # 行 9 の実行中は、時刻になった行 0 も実行されない
    queue.add(9)
    assert runs.started.wait(timeout=WAIT_SEC)
    queue.add(0)
    # 実行
    queue.replace([1])
    runs.resume.set()
    runs.wait(2)
    time.sleep(QUIET_SEC)
    # 検証
    assert runs.calls == [9, 1]


@pytest.mark.usefixtures("_no_jitter")
def test_retry_queue_replace_when_running(
    make_queue: Callable[..., RetryQueue], monkeypatch: pytest.MonkeyPatch
) -> None:
    """実行中に入れ替えた行の間隔を最初に戻す（正常系）。"""
    # 準備
    intervals: list[float] = []
    real_due = retry_queue_module._due

    def recording_due(interval: float) -> float:
        intervals.append(interval)
        return real_due(interval)

    monkeypatch.setattr(retry_queue_module, "_due", recording_due)
    runs = _HeldRuns([True, False])
    queue = make_queue(runs)
    queue.add(0)
    assert runs.started.wait(timeout=WAIT_SEC)
    # 実行
    replaced = time.monotonic()
    queue.replace([0])
    runs.resume.set()
    runs.wait(2)
    # 検証
    assert runs.calls == [0, 0]
    # 実行中の結果を入れ替えた後の項目に反映すると、2 倍の間隔が 3 件目に加わる
    assert intervals == [FIRST_SEC, FIRST_SEC]
    assert runs.times[1] - replaced >= FIRST_SEC


def test_retry_queue_stop(make_queue: Callable[..., RetryQueue]) -> None:
    """終了の後は再試行しない（正常系）。"""
    # 準備
    runs = _HeldRuns([False, False, False])
    queue = make_queue(runs)
    # 行 9 の実行中は、時刻になった行 0 も実行されない
    queue.add(9)
    assert runs.started.wait(timeout=WAIT_SEC)
    queue.add(0)
    thread = queue._thread
    assert thread is not None
    # 実行
    queue.stop()
    queue.add(1)
    runs.resume.set()
    time.sleep(QUIET_SEC)
    thread.join(timeout=WAIT_SEC)
    # 検証
    assert runs.calls == [9]
    assert not thread.is_alive()
