"""文書のキャッシュのメモリの上限の判定・破棄・補正。"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from project_index.shared.memory import read_rss_bytes, trim_free_memory
from project_index.shared.runtime import BYTES_PER_MB, RUNTIME_RECORD_INTERVAL_SEC

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.cache_ledger import CacheLedger, CacheUnit

__all__ = ["ADJUST_INTERVAL_SEC", "LIMIT_FLOOR_RATIO", "CacheBudget", "DropUnit"]

logger = logging.getLogger(__name__)

# キャッシュの上限を補正する間隔の秒数
ADJUST_INTERVAL_SEC = 10
# 設定した上限に対する、補正した上限の下限の割合
LIMIT_FLOOR_RATIO = 0.25

# 1 つの単位を全てのキャッシュから破棄し、合計から減ったバイト数を返却する関数
type DropUnit = Callable[[CacheUnit], int]


class CacheBudget:
    """台帳の合計が上限を超えたら最も前に使用した単位から破棄し、RSS の実測から上限を補正する。"""

    def __init__(
        self,
        ledger: CacheLedger,
        limit_bytes: int,
        *,
        drop: DropUnit,
        prune: Callable[[], None],
    ) -> None:
        self.ledger = ledger
        # 端末の設定の上限（バイト）
        self.limit_bytes = limit_bytes
        self.read_rss: Callable[[], int | None] = read_rss_bytes
        self.trim: Callable[[], bool] = trim_free_memory
        self.interval: float = ADJUST_INTERVAL_SEC
        self.prune_interval: float = RUNTIME_RECORD_INTERVAL_SEC
        self._drop = drop
        self._prune = prune
        # 判定に使用する、補正した上限
        self._limit = limit_bytes
        # キャッシュを除いた RSS の、補正を始めてからの最小（`None` の間は補正しない）
        self._baseline: int | None = None
        # 前回の補正の後に破棄したか
        self._evicted = False
        # 上限を超えた 1 単位として警告を残した単位
        self._warned: CacheUnit | None = None
        # 破棄を 1 つずつ進める排他（キャッシュと台帳の排他より先に取る）
        self._evicting = threading.Lock()
        # 補正のスレッドを終える合図
        self._stopped = threading.Event()

    @property
    def limit(self) -> int:
        """判定に使用する上限を返却する。"""
        return self._limit

    def enforce(self) -> None:
        """合計が上限を超えていれば、最も前に使用した単位から上限以下になるまで破棄する。"""
        # 上限以下: 破棄せずに、警告済みの単位を忘れる
        if self.ledger.total <= self._limit:
            if self._warned is not None:
                with self._evicting:
                    self._warned = None
            return
        with self._evicting:
            self._evict()
            self._warn_single_unit()

    def adjust(self) -> None:
        """OS に返却されないメモリの分を上限から差し引き、上限を判定する。"""
        limit = self._adjusted_limit()
        with self._evicting:
            self._limit = limit
        self.enforce()

    def set_baseline(self) -> None:
        """今の RSS からキャッシュの大きさを差し引いた値を、補正の基準にする。"""
        # 配信元の読み込みの一時の領域を基準に含めない
        self.trim()
        rss = self.read_rss()
        if rss is not None:
            self._baseline = max(0, rss - self.ledger.total)

    def start(self) -> threading.Thread:
        """今の RSS を基準にし、間隔ごとに上限を補正し、使用しなくなった要素を削除するスレッドを起こして返却する。"""
        # 基準を記録できなくても呼び出し元の処理を止めず、スレッドの中で次の間隔に記録し直す
        try:
            self.set_baseline()
        except Exception:
            logger.exception("キャッシュの上限の補正の基準を記録できなかった")

        def work() -> None:
            pruned_at = time.monotonic()
            while not self._stopped.wait(self.interval):
                try:
                    if self._baseline is None:
                        self.set_baseline()
                    self.adjust()
                    if time.monotonic() - pruned_at >= self.prune_interval:
                        pruned_at = time.monotonic()
                        self._prune()
                except Exception:
                    logger.exception("キャッシュの上限の補正に失敗した")

        thread = threading.Thread(target=work, name="project-index-cache-budget", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        """補正のスレッドを終える（止めた後に `start` を呼んでも補正しない）。"""
        self._stopped.set()

    def _adjusted_limit(self) -> int:
        """RSS の増加のうちキャッシュに含まれない分を差し引いた上限を返却する。"""
        rss = self.read_rss()
        # 基準が決まる前・RSS を取得できない環境: 設定した上限のみで判定する
        if self._baseline is None or rss is None:
            return self.limit_bytes
        with self._evicting:
            evicted, self._evicted = self._evicted, False
        # 破棄したか、RSS が見込みを超えている: 解放済みの領域を返却してから測り直す
        if evicted or rss > self._baseline + self.limit_bytes:
            self.trim()
            rss = self.read_rss() or rss
        outside = max(0, rss - self.ledger.total)
        # 基準の記録の時点に処理中だった要求の一時の領域が、基準に残り続けないようにする
        self._baseline = min(self._baseline, outside)
        unreturned = outside - self._baseline
        return max(int(self.limit_bytes * LIMIT_FLOOR_RATIO), self.limit_bytes - unreturned)

    def _evict(self) -> None:
        """上限以下か残り 1 単位になるまで破棄し、破棄した単位を 1 行でログに残す（`_evicting` の中で呼ぶ）。"""
        items: list[dict[str, object]] = []
        freed = 0
        # 破棄の間に読み込まれ続けても終わるよう、始めた時点の単位の数までにする
        for _ in range(self.ledger.count()):
            unit = self.ledger.oldest()
            if unit is None or self.ledger.total <= self._limit:
                break
            row = self.ledger.row(unit)
            items.append(
                {
                    "kind": unit.kind,
                    "source": unit.source,
                    "worktree": str(unit.root) if unit.kind == "worktree" else None,
                    "entries": row.entries,
                    "mb": None if row.mb is None else round(row.mb, 2),
                }
            )
            freed += self._drop(unit)
            # 破棄の間にほかのスレッドが読み込んで残っている: 続けて同じ単位を選ばない
            self.ledger.use(unit)
        if not items:
            return
        self._evicted = True
        logger.info(
            "キャッシュを破棄した（evicted=%d freed_mb=%.2f cache_mb=%.2f cache_limit_mb=%.2f）",
            len(items),
            freed / BYTES_PER_MB,
            self.ledger.total / BYTES_PER_MB,
            self._limit / BYTES_PER_MB,
            extra={"evicted_items": items},
        )

    def _warn_single_unit(self) -> None:
        """残りの 1 単位が上限を超えていれば、単位ごとに 1 回だけ警告する（`_evicting` の中で呼ぶ）。"""
        last = self.ledger.last()
        if last is None or self.ledger.oldest() is not None:
            return
        unit, size = last
        if size <= self._limit or unit == self._warned:
            return
        self._warned = unit
        logger.warning(
            "キャッシュの 1 単位がメモリの上限を超えている（kind=%s source=%s mb=%.2f limit_mb=%.2f）",
            unit.kind,
            unit.source,
            size / BYTES_PER_MB,
            self._limit / BYTES_PER_MB,
        )
