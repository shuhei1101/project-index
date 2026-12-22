"""PoC: 文書のキャッシュ全体の大きさの上限と、最も前に使用した単位からの破棄。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from project_index.features.documents.pool import ENABLED as SHARE
from project_index.features.documents.pool import POOL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.types import Document

# 本文の大きさに対する、値の辞書などの倍率と、文書 1 件ごとの固定の大きさ（計測から求める）
BODY_FACTOR = float(os.environ.get("PI_POC_BODY_FACTOR", "1.2"))
DOCUMENT_BYTES = int(os.environ.get("PI_POC_DOC_BYTES", "3200"))
FILE_BYTES = 700
# 要素の大きさの合計に対する RSS の増加の倍率（PYTHONMALLOC=malloc の計測で (3371 - 334) / 2337）
RSS_FACTOR = float(os.environ.get("PI_POC_RSS_FACTOR", "1.3"))
DATES_ENTRY_BYTES = int(os.environ.get("PI_POC_DATES_BYTES", "120"))
TRIM_INTERVAL_SEC = 10.0
# PoC: 1 なら、malloc_trim の後の RSS から、キャッシュに含まれない分を差し引いて上限を決め直す
FEEDBACK = os.environ.get("PI_POC_FEEDBACK", "0") == "1"
START_RSS_BYTES = 230 * 1024 * 1024
TRIM = os.environ.get("PI_POC_TRIM", "1") == "1"


def documents_weight(documents: Sequence[Document]) -> int:
    """ファイル 1 つの読み込みの結果の大きさを見積もる。"""
    total = FILE_BYTES
    return total + sum(document_weight(document) for document in documents)


def document_weight(document: Document) -> int:
    """文書 1 件の大きさを見積もる。"""
    size = sys.getsizeof(document.body)
    # 本文のファイルを持たない文書は、本文と同じ内容の値の辞書も持つ
    return size + DOCUMENT_BYTES + (int(size * BODY_FACTOR) if document.body_path is None else 0)


def _rss() -> int:
    with open("/proc/self/statm", encoding="ascii") as statm:
        return int(statm.read().split()[1]) * 4096


class CacheBudget:
    """単位（ワークツリー・配信元のリビジョン・日時）ごとの大きさを持ち、上限を超えたら使用した順に破棄する。"""

    def __init__(self, max_bytes: int | None) -> None:
        self.max_bytes = max_bytes
        self.limit = max_bytes
        self._lock = threading.Lock()
        self._units: OrderedDict[tuple[str, object], tuple[int, Callable[[], None]]] = OrderedDict()
        self._total = 0
        self.evicted = 0
        self.trims = 0
        self.trim_sec = 0.0
        self._last_trim = 0.0
        self._pending = threading.Event()
        if max_bytes is not None and TRIM:
            threading.Thread(target=self._trim_loop, daemon=True).start()

    def has(self, unit: tuple[str, object], size: int) -> bool:
        """単位を同じ大きさで持っているか。"""
        with self._lock:
            found = self._units.get(unit)
            return found is not None and found[0] == int(size * RSS_FACTOR)

    def touch(self, unit: tuple[str, object], size: int, drop: Callable[[], None]) -> None:
        """単位の大きさを更新して最後に使用したものにし、上限を超えた分を破棄する。"""
        dropped: list[Callable[[], None]] = []
        size = int(size * RSS_FACTOR)
        if SHARE:
            self._touch_shared(unit, size, drop)
            return
        with self._lock:
            before = self._units.pop(unit, None)
            self._total += size - (before[0] if before else 0)
            self._units[unit] = (size, drop)
            while (
                self.max_bytes is not None and self._total > self.max_bytes and len(self._units) > 1
            ):
                _, (freed, action) = self._units.popitem(last=False)
                self._total -= freed
                dropped.append(action)
        for action in dropped:
            action()
        if dropped:
            self.evicted += len(dropped)
            self._pending.set()

    def _shared_total(self) -> int:
        """共有する文書の生きている分と、日時の合計。"""
        dates = sum(size for (kind, _), (size, _) in self._units.items() if kind == "dates")
        return int(POOL.total * RSS_FACTOR) + dates

    def _touch_shared(self, unit: tuple[str, object], size: int, drop: Callable[[], None]) -> None:
        """PoC: 生きている文書の合計で判定し、上限以下になるまで最も前に使用した単位から破棄する。"""
        with self._lock:
            self._units.pop(unit, None)
            self._units[unit] = (size, drop)
        if self._evict_shared():
            self._pending.set()

    def _evict_shared(self) -> bool:
        """上限以下になるまで、最も前に使用した単位から破棄する（破棄したら真）。"""
        dropped = False
        while True:
            with self._lock:
                self._total = self._shared_total()
                if self.max_bytes is None or self._total <= self.max_bytes or len(self._units) <= 1:
                    break
                _, (_, action) = self._units.popitem(last=False)
            action()
            dropped = True
            self.evicted += 1
        return dropped

    def _trim_loop(self) -> None:
        libc = ctypes.CDLL("libc.so.6")
        while True:
            pending = self._pending.wait(TRIM_INTERVAL_SEC)
            self._pending.clear()
            # 破棄が無くても、RSS が上限を超えていれば返却と上限の決め直しを行う
            over = FEEDBACK and _rss() > START_RSS_BYTES + (self.limit or 0)
            if not pending and not over:
                continue
            started = time.perf_counter()
            libc.malloc_trim(0)
            self.trim_sec = max(self.trim_sec, time.perf_counter() - started)
            self.trims += 1
            if FEEDBACK and self.limit is not None:
                outside = max(0, _rss() - START_RSS_BYTES - self._total)
                self.max_bytes = max(self.limit // 4, self.limit - outside)
                if SHARE and self._evict_shared():
                    libc.malloc_trim(0)
            time.sleep(TRIM_INTERVAL_SEC)

    def report(self) -> dict[str, object]:
        with self._lock:
            kinds: dict[str, list[float]] = {}
            for (kind, _), (size, _) in self._units.items():
                row = kinds.setdefault(kind, [0, 0.0])
                row[0] += 1
                row[1] = round(row[1] + size / 1048576, 1)
            return {
                "total_mb": round(self._total / 1048576, 1),
                "elements_mb": round(self._total / 1048576 / RSS_FACTOR, 1),
                "kinds": kinds,
                "evicted": self.evicted,
                "shared": POOL.shared,
                "documents": len(POOL),
                "trims": self.trims,
                "effective_mb": None if self.max_bytes is None else self.max_bytes // 1048576,
                "trim_max_sec": round(self.trim_sec, 3),
            }
