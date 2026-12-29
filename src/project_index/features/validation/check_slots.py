"""書き込みの検査の同時起動数の制限と、検査の並列の実行。"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from project_index.shared.deadline import Deadline

# 同時に起動する検査の子プロセスの数（サーバー全体）
CHECK_CONCURRENCY = 4
# 枠を待つ間に書き込みの期限を過ぎたときの次の手順
RETRY_STEP = "時間を置いてから再実行してください"


class CheckSlots:
    """サーバー全体で同時に起動する検査の数を制限する枠。"""

    def __init__(self, size: int = CHECK_CONCURRENCY) -> None:
        self._semaphore = threading.Semaphore(size)

    @contextlib.contextmanager
    def hold(self, deadline: Deadline | None) -> Generator[None]:
        """枠を 1 つ、期限までの残りの時間の範囲で待って確保する（`None` は読み取りの検査で、枠を使用しない）。"""
        if deadline is None:
            yield
            return
        deadline.check()
        if not self._semaphore.acquire(timeout=deadline.remaining()):
            raise deadline.exceeded(RETRY_STEP)
        try:
            # 待つ間に期限を過ぎた: 処理を始めない
            deadline.check()
            yield
        finally:
            self._semaphore.release()


def run_parallel[T](jobs: Sequence[Callable[[], T]]) -> list[T]:
    """処理の並びを `CHECK_CONCURRENCY` 本までのスレッドで並べて実行し、並びの順に結果を返却する。"""
    if len(jobs) <= 1:
        return [job() for job in jobs]
    with ThreadPoolExecutor(CHECK_CONCURRENCY) as pool:
        # 要求の応答の上限を子プロセスの待ちに適用するため、処理ごとに呼び出し元の文脈のコピーで実行する
        futures = [pool.submit(contextvars.copy_context().run, job) for job in jobs]
        wait(futures, return_when=FIRST_EXCEPTION)
        # 例外が出た: まだ始めていない処理を取り消し、実行中の処理の終了を待つ
        pool.shutdown(wait=True, cancel_futures=True)
    for future in futures:
        if not future.cancelled():
            error = future.exception()
            if error is not None:
                raise error
    return [future.result() for future in futures]
