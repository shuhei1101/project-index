"""PoC: 文書のキャッシュ全体の大きさの上限と、最も前に使用した単位からの破棄。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.types import Document

# 本文の大きさに対する、値の辞書などの倍率と、文書 1 件ごとの固定の大きさ（計測から求める）
BODY_FACTOR = float(os.environ.get("PI_POC_BODY_FACTOR", "1.2"))
DOCUMENT_BYTES = int(os.environ.get("PI_POC_DOC_BYTES", "3200"))
FILE_BYTES = 700
# 要素の大きさの合計に対する RSS の増加の倍率（PYTHONMALLOC=malloc の計測で (3371 - 334) / 2337）
RSS_FACTOR = float(os.environ.get("PI_POC_RSS_FACTOR", "1.3"))
DATES_ENTRY_BYTES = int(os.environ.get("PI_POC_DATES_BYTES", "400"))
TRIM_INTERVAL_SEC = 10.0
TRIM = os.environ.get("PI_POC_TRIM", "1") == "1"


def documents_weight(documents: Sequence[Document]) -> int:
    """ファイル 1 つの読み込みの結果の大きさを見積もる。"""
    total = FILE_BYTES
    for document in documents:
        size = sys.getsizeof(document.body)
        # 本文のファイルを持たない文書は、本文と同じ内容の値の辞書も持つ
        total += size + DOCUMENT_BYTES + (int(size * BODY_FACTOR) if document.body_path is None else 0)
    return total


class CacheBudget:
    """単位（ワークツリー・配信元のリビジョン・日時）ごとの大きさを持ち、上限を超えたら使用した順に破棄する。"""

    def __init__(self, max_bytes: int | None) -> None:
        self.max_bytes = max_bytes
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

    def _trim_loop(self) -> None:
        libc = ctypes.CDLL("libc.so.6")
        while True:
            self._pending.wait()
            self._pending.clear()
            started = time.perf_counter()
            libc.malloc_trim(0)
            self.trim_sec = max(self.trim_sec, time.perf_counter() - started)
            self.trims += 1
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
                "trims": self.trims,
                "trim_max_sec": round(self.trim_sec, 3),
            }
