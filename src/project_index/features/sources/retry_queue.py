"""一時的に読み込みに失敗した配信元の行を、間隔を空けて裏で再試行する待ち行列。"""

from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# 一時的に失敗した後、1 回目の再試行までの秒数
RETRY_FIRST_SEC = 10
# 2 倍ずつ延長する間隔の上限の秒数
RETRY_MAX_SEC = 160
# 間隔に掛ける乱数の下限（上限は 1.0）
RETRY_JITTER_MIN = 0.8


@dataclass(slots=True, kw_only=True)
class _RetryItem:
    """再試行の対象 1 件の、次の時刻と間隔。"""

    # 次に実行する時刻（`time.monotonic`）
    due: float
    # 乱数を掛ける前の、今の間隔の秒数
    interval: float
    running: bool = False


def _due(interval: float) -> float:
    """間隔に乱数を掛けた、次に実行する時刻を返す。"""
    # 乱数は実行の時刻をずらすためだけに使用する
    return time.monotonic() + interval * random.uniform(RETRY_JITTER_MIN, 1.0)  # noqa: S311


class RetryQueue:
    """再試行の対象の行の位置と次の時刻を持ち、時刻になった行から 1 件ずつ実行する。"""

    def __init__(self, run: Callable[[int], bool]) -> None:
        # 行の位置を受け取って再試行し、続ける場合に True を返却する処理
        self._run = run
        self._items: dict[int, _RetryItem] = {}
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def add(self, index: int) -> None:
        """行を再試行の対象に追加する（待っている行は変えない）。"""
        with self._condition:
            current = self._items.get(index)
            # 実行中の行は新しい項目に入れ替え、実行中の結果で対象から除外されないようにする
            if current is not None and not current.running:
                return
            self._put(index)

    def replace(self, indexes: Iterable[int]) -> None:
        """待っている再試行を全て取り消し、指定した行のみを対象にする。"""
        with self._condition:
            self._items.clear()
            for index in indexes:
                self._put(index)
            self._condition.notify_all()

    def stop(self) -> None:
        """対象を全て除外し、裏のスレッドを終える（実行中の再試行の終わりを待たない）。"""
        with self._condition:
            self._stopped = True
            self._items.clear()
            self._condition.notify_all()

    def _put(self, index: int) -> None:
        """最初の間隔の項目を加え、裏のスレッドを始めて通知する（`_condition` の中で呼ぶ）。"""
        if self._stopped:
            return
        self._items[index] = _RetryItem(due=_due(RETRY_FIRST_SEC), interval=RETRY_FIRST_SEC)
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._work, name="project-index-source-retry", daemon=True
            )
            self._thread.start()
        self._condition.notify_all()

    def _take(self) -> tuple[int, _RetryItem] | None:
        """最も早い時刻の項目を、その時刻まで待って実行中にする。終了したら `None` を返す。"""
        with self._condition:
            while not self._stopped:
                if not self._items:
                    self._condition.wait()
                    continue
                index, item = min(self._items.items(), key=lambda pair: pair[1].due)
                remaining = item.due - time.monotonic()
                # 時刻になった: 実行中にして取り出す
                if remaining <= 0:
                    item.running = True
                    return index, item
                # 待つ間に対象が変わった場合は選び直す
                self._condition.wait(remaining)
        return None

    def _work(self) -> None:
        """次の時刻が最も早い行から 1 件ずつ実行する（裏のスレッドの処理）。"""
        while (taken := self._take()) is not None:
            index, item = taken
            try:
                again = self._run(index)
            except Exception:
                logger.exception("配信元の再試行に失敗した（sources[%s]）", index)
                again = True
            with self._condition:
                # 実行中に対象が入れ替わったか終了した: 結果を対象に反映しない
                if self._items.get(index) is not item:
                    continue
                if again:
                    item.running = False
                    item.interval = min(item.interval * 2, RETRY_MAX_SEC)
                    item.due = _due(item.interval)
                else:
                    del self._items[index]
