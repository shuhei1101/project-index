from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.cache_budget import CacheBudget
from project_index.features.documents.cache_ledger import CacheLedger, CacheUnit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

A = CacheUnit(kind="dates", source="a", root=Path("/a"))
B = CacheUnit(kind="dates", source="b", root=Path("/b"))
C = CacheUnit(kind="dates", source="c", root=Path("/c"))
MB = 1024 * 1024


class _Bench:
    """台帳と、破棄・RSS の取得・返却の偽物をつないだ上限。"""

    def __init__(self, limit: int) -> None:
        self.ledger = CacheLedger()
        self.dropped: list[CacheUnit] = []
        self.trims = 0
        self.pruned = 0
        self.rss: int | None = 100
        self.budget = CacheBudget(self.ledger, limit, drop=self.drop, prune=self.prune)
        self.budget.read_rss = lambda: self.rss
        self.budget.trim = self.trim

    def keep(self, unit: CacheUnit, size: int) -> None:
        """単位の大きさを記録し、最後に使用したものにする。"""
        self.ledger.set_extra(unit, entries=1, size=size)
        self.ledger.use(unit)

    def drop(self, unit: CacheUnit) -> int:
        self.dropped.append(unit)
        return self.ledger.set_extra(unit, entries=0, size=0)

    def trim(self) -> bool:
        self.trims += 1
        return True

    def prune(self) -> None:
        self.pruned += 1


@pytest.fixture
def make_bench() -> Callable[[int], _Bench]:
    """上限のバイト数を受けて、偽物をつないだ上限を作る関数を返す。"""
    return _Bench


@pytest.fixture
def started() -> Iterator[list[_Bench]]:
    """補正のスレッドを始めたものを受け取り、テストの後に止める。"""
    benches: list[_Bench] = []
    yield benches
    for bench in benches:
        bench.budget.stop()


def _wait_until(condition: Callable[[], bool]) -> None:
    """条件が成り立つまで最大 10 秒待つ。"""
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def _lines(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.levelno == level]


def test_cache_budget_enforce(
    make_bench: Callable[[int], _Bench], caplog: pytest.LogCaptureFixture
) -> None:
    """最も前に使用した単位から破棄する（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    bench = make_bench(2 * MB)
    bench.keep(A, MB)
    bench.keep(B, MB)
    bench.keep(C, MB)
    bench.ledger.use(A)
    # 実行
    bench.budget.enforce()
    # 検証
    assert bench.dropped == [B]
    record = _lines(caplog, logging.INFO)[0]
    assert record.getMessage() == (
        "キャッシュを破棄した（evicted=1 freed_mb=1.00 cache_mb=2.00 cache_limit_mb=2.00）"
    )
    assert vars(record)["evicted_items"] == [
        {"kind": "dates", "source": "b", "worktree": None, "entries": 1, "mb": 1.0}
    ]


def test_cache_budget_enforce_when_under_limit(
    make_bench: Callable[[int], _Bench], caplog: pytest.LogCaptureFixture
) -> None:
    """上限以下なら破棄しない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    bench = make_bench(3 * MB)
    bench.keep(A, MB)
    bench.keep(B, MB)
    bench.keep(C, MB)
    # 実行
    bench.budget.enforce()
    # 検証
    assert bench.dropped == []
    assert caplog.records == []


def test_cache_budget_enforce_when_single_unit(
    make_bench: Callable[[int], _Bench], caplog: pytest.LogCaptureFixture
) -> None:
    """残りの 1 単位は破棄せず 1 回だけ警告する（正常系）。"""
    # 準備
    bench = make_bench(MB)
    bench.keep(A, 2 * MB)
    # 実行
    bench.budget.enforce()
    bench.budget.enforce()
    # 検証
    assert bench.dropped == []
    assert [record.getMessage() for record in _lines(caplog, logging.WARNING)] == [
        "キャッシュの 1 単位がメモリの上限を超えている（kind=dates source=a mb=2.00 limit_mb=1.00）"
    ]


def test_cache_budget_enforce_when_single_unit_recovered(
    make_bench: Callable[[int], _Bench], caplog: pytest.LogCaptureFixture
) -> None:
    """上限以下に戻った後に再び超えたら、もう一度警告する（正常系）。"""
    # 準備
    bench = make_bench(MB)
    bench.keep(A, 2 * MB)
    bench.budget.enforce()
    bench.keep(A, MB)
    bench.budget.enforce()
    bench.keep(A, 2 * MB)
    # 実行
    bench.budget.enforce()
    # 検証
    assert len(_lines(caplog, logging.WARNING)) == 2


def test_cache_budget_enforce_when_reloaded_while_dropping(
    make_bench: Callable[[int], _Bench], caplog: pytest.LogCaptureFixture
) -> None:
    """破棄の間に読み込まれ続けても終わる（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    bench = make_bench(MB)
    bench.keep(A, MB)
    bench.keep(B, MB)

    def drop_and_reload(unit: CacheUnit) -> int:
        freed = bench.drop(unit)
        bench.keep(unit, MB)
        return freed

    budget = CacheBudget(bench.ledger, MB, drop=drop_and_reload, prune=bench.prune)
    # 実行
    budget.enforce()
    # 検証
    assert bench.dropped == [A, B]
    assert "evicted=2 freed_mb=2.00" in _lines(caplog, logging.INFO)[0].getMessage()


def test_cache_budget_adjust(make_bench: Callable[[int], _Bench]) -> None:
    """キャッシュに含まれない RSS の増加を上限から差し引く（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.set_baseline()
    bench.rss = 400
    # 実行
    bench.budget.adjust()
    # 検証
    assert bench.budget.limit == 700


def test_cache_budget_adjust_when_recovered(make_bench: Callable[[int], _Bench]) -> None:
    """RSS が減れば設定した上限に戻す（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.set_baseline()
    bench.rss = 400
    bench.budget.adjust()
    bench.rss = 100
    # 実行
    bench.budget.adjust()
    # 検証
    assert bench.budget.limit == 1000


def test_cache_budget_adjust_when_baseline_lowered(make_bench: Callable[[int], _Bench]) -> None:
    """キャッシュを除いた RSS が基準より小さければ、基準を置き換える（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.rss = 500
    bench.budget.set_baseline()
    bench.rss = 100
    bench.budget.adjust()
    lowered = bench.budget.limit
    bench.rss = 400
    # 実行
    bench.budget.adjust()
    # 検証
    assert lowered == 1000
    assert bench.budget.limit == 700


def test_cache_budget_adjust_when_floor(make_bench: Callable[[int], _Bench]) -> None:
    """上限を下限の割合より小さくしない（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.set_baseline()
    bench.trims = 0
    bench.rss = 5000
    # 実行
    bench.budget.adjust()
    # 検証
    assert bench.budget.limit == 250
    assert bench.trims == 1


def test_cache_budget_adjust_when_evicted(make_bench: Callable[[int], _Bench]) -> None:
    """破棄した後の 1 回だけ OS に返却する（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.set_baseline()
    bench.keep(A, 800)
    bench.keep(B, 800)
    bench.budget.enforce()
    bench.trims = 0
    # 実行
    bench.budget.adjust()
    bench.budget.adjust()
    # 検証
    assert bench.dropped == [A]
    assert bench.trims == 1


def test_cache_budget_adjust_when_rss_unreadable(make_bench: Callable[[int], _Bench]) -> None:
    """RSS を取得できなければ設定した上限で判定する（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.set_baseline()
    bench.rss = None
    # 実行
    bench.budget.adjust()
    # 検証
    assert bench.budget.limit == 1000


def test_cache_budget_set_baseline(make_bench: Callable[[int], _Bench]) -> None:
    """返却の後の RSS からキャッシュの大きさを差し引いた値を基準にする（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.keep(A, 200)
    bench.rss = 900

    def trim() -> bool:
        bench.rss = 500
        return True

    bench.budget.trim = trim
    # 実行
    bench.budget.set_baseline()
    bench.rss = 800
    bench.budget.adjust()
    # 検証
    assert bench.budget.limit == 700


def test_cache_budget_start(make_bench: Callable[[int], _Bench], started: list[_Bench]) -> None:
    """始めた時点の RSS を基準にし、間隔ごとに補正する（正常系）。"""
    # 準備
    bench = make_bench(1000)
    started.append(bench)
    bench.budget.interval = 0.01
    bench.budget.prune_interval = 0.01
    # 実行
    bench.budget.start()
    bench.rss = 400
    # 検証
    _wait_until(lambda: bench.budget.limit == 700)
    _wait_until(lambda: bench.pruned > 0)
    assert bench.trims == 1


def test_cache_budget_stop(make_bench: Callable[[int], _Bench]) -> None:
    """補正のスレッドを終える（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.interval = 3600
    thread = bench.budget.start()
    # 実行
    bench.budget.stop()
    thread.join(timeout=10)
    # 検証
    assert thread.is_alive() is False


def test_cache_budget_stop_when_started_after(make_bench: Callable[[int], _Bench]) -> None:
    """終了の合図の後に開始しても補正しない（正常系）。"""
    # 準備
    bench = make_bench(1000)
    bench.budget.interval = 0.01
    calls: list[int] = []

    def read_rss() -> int | None:
        calls.append(1)
        return 100

    bench.budget.read_rss = read_rss
    bench.budget.stop()
    # 実行
    thread = bench.budget.start()
    thread.join(timeout=10)
    # 検証
    assert thread.is_alive() is False
    # 基準の記録の 1 回のみ
    assert calls == [1]


def test_cache_budget_start_when_failed(
    make_bench: Callable[[int], _Bench],
    started: list[_Bench],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """補正の例外をログに書いて続ける（異常系）。"""
    # 準備
    bench = make_bench(1000)
    started.append(bench)
    bench.budget.interval = 0.01
    calls: list[int] = []

    def read_rss() -> int | None:
        calls.append(1)
        # 1 回目は基準の記録、2 回目は最初の補正
        if len(calls) == 2:
            raise RuntimeError
        return 100

    bench.budget.read_rss = read_rss
    # 実行
    bench.budget.start()
    _wait_until(lambda: len(calls) >= 4)
    # 検証
    assert [record.getMessage() for record in _lines(caplog, logging.ERROR)] == [
        "キャッシュの上限の補正に失敗した"
    ]


def test_cache_budget_start_when_baseline_failed(
    make_bench: Callable[[int], _Bench],
    started: list[_Bench],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """基準の記録の例外をログに書き、次の間隔で記録し直して補正する（異常系）。"""
    # 準備
    bench = make_bench(1000)
    started.append(bench)
    bench.budget.interval = 0.01
    calls: list[int] = []

    def read_rss() -> int | None:
        calls.append(1)
        # 1 回目は開始の時点の記録、2 回目は記録し直し、3 回目からは補正
        if len(calls) == 1:
            raise RuntimeError
        return 100 if len(calls) == 2 else 400

    bench.budget.read_rss = read_rss
    # 実行
    bench.budget.start()
    # 検証
    _wait_until(lambda: bench.budget.limit == 700)
    assert [record.getMessage() for record in _lines(caplog, logging.ERROR)] == [
        "キャッシュの上限の補正の基準を記録できなかった"
    ]
