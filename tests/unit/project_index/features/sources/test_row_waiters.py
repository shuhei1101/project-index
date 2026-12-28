from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

import pytest

from project_index.features.sources.row_waiters import RowWaiters
from project_index.shared.deadline import Deadline, RequestLimits, request_limits
from project_index.shared.errors import SourceLoadingError

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import SourceEntry


@pytest.fixture
def loading_row(make_entry: Callable[..., SourceEntry]) -> RowWaiters:
    """行 a の読み込みが終わっていない、行の待ちを返す。"""
    waiters = RowWaiters(loading=True)
    waiters.start([make_entry("/tmp/a/project-index.yaml", source_id="a")], started=True)
    return waiters


def _limits() -> RequestLimits:
    """配信元の読み込みの待ちの残りが 0.1 秒の、要求の待ちの上限を作る。"""
    return RequestLimits(
        source_load=Deadline(
            limit_sec=0.1, started=time.monotonic(), key="timeouts.source_load_sec"
        )
    )


def test_row_waiters_wait_for_when_timeout(loading_row: RowWaiters) -> None:
    """期限までに終わらない読み込みを待ち続けない（異常系）。"""
    # 実行
    with request_limits(_limits()), pytest.raises(SourceLoadingError) as exc_info:
        asyncio.run(loading_row.wait_for(ids=["a"]))
    remaining = list(loading_row._waiters)
    loading_row.finish_row(0)
    with request_limits(_limits()):
        asyncio.run(loading_row.wait_for(ids=["a"]))
    # 検証
    assert exc_info.value.sources == ["a"]
    assert exc_info.value.limit_sec == 0.1
    assert exc_info.value.limit_key == "timeouts.source_load_sec"
    assert remaining == []


def test_row_waiters_wait_id_when_timeout(loading_row: RowWaiters) -> None:
    """期限までに終わらない読み込みを待ち続けない（異常系）。"""
    # 実行・検証
    with request_limits(_limits()), pytest.raises(SourceLoadingError) as exc_info:
        loading_row.wait_id("a")
    assert exc_info.value.sources == ["a"]
