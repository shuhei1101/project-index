"""解析結果の保存先の、間隔ごとの保存・最終使用日時の更新・容量の確認。"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from project_index.shared.runtime import BYTES_PER_MB, RUNTIME_RECORD_INTERVAL_SEC

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.parse_store import ParseStore
    from project_index.features.documents.parsed import RowRef, Table

logger = logging.getLogger(__name__)

# 起動時の裏の検査の終了を確認する間隔の秒数
READY_POLL_SEC = 1
# 最終使用日時の更新を省く秒数（1 日）
TOUCH_INTERVAL_SEC = 86400


class ParseUpkeep:
    """裏のスレッドで、保存先の保存・更新・削除を間隔ごとに進める。"""

    def __init__(
        self,
        store: ParseStore,
        limit_bytes: int,
        *,
        live_rows: Callable[[], dict[Table, set[RowRef]]],
        take_schema_results: Callable[[], dict[str, str | None]],
    ) -> None:
        self.store = store
        self.limit_bytes = limit_bytes
        # メモリに保持している解析結果の行を返却する関数
        self.live_rows = live_rows
        # 前回の呼び出しの後に検査したスキーマの結果を返却する関数
        self.take_schema_results = take_schema_results
        self.interval: float = RUNTIME_RECORD_INTERVAL_SEC
        # 取り出した後に、まだ保存できていないスキーマの検査結果
        self._schema_results: dict[str, str | None] = {}
        self._stopped = threading.Event()

    def start(self, busy: Callable[[], bool]) -> threading.Thread:
        """裏のスレッドを起こし、起動時の裏の検査の終了後と間隔ごとに手入れをする。"""

        def work() -> None:
            while busy():
                if self._stopped.wait(READY_POLL_SEC):
                    return
            self.run_once(first=True)
            while not self._stopped.wait(self.interval):
                self.run_once()

        thread = threading.Thread(target=work, name="project-index-parse-upkeep", daemon=True)
        thread.start()
        return thread

    def run_once(self, *, first: bool = False) -> None:
        """待っている保存・スキーマの検査結果の保存・最終使用日時の更新・容量の確認をする。"""
        try:
            # 使用できない状態なら再び開き、開けなければ次の間隔まで待つ
            if not self.store.database.open():
                return
            self.store.save_pending()
            self._save_schema_results()
            self.store.touch(int(time.time()) - TOUCH_INTERVAL_SEC)
            changed = self.store.take_changed()
            if first or changed:
                self._enforce_limit()
        except Exception:
            logger.exception("解析結果の保存先の手入れに失敗した")

    def stop(self) -> None:
        """裏のスレッドを終える（実行中の 1 回は終わりを待たない）。"""
        self._stopped.set()

    def _save_schema_results(self) -> None:
        """スキーマの検査結果を保存する（保存できなければ、次の間隔で再び保存する）。"""
        self._schema_results |= self.take_schema_results()
        if self._schema_results and self.store.save_schema_results(self._schema_results) == "done":
            self._schema_results = {}

    def _enforce_limit(self) -> None:
        """ファイルの大きさが上限を超えていれば、使用していない解析結果から削除する。"""
        before = self.store.database.file_bytes()
        if before <= self.limit_bytes:
            return
        # このプロセスが使用している行を、最後に使用したものにしてから削除する
        self.store.touch(int(time.time()), rows=self.live_rows())
        deleted = self.store.delete_oldest(self.limit_bytes)
        if not deleted:
            return
        after = self.store.database.file_bytes()
        logger.info(
            "解析結果を削除した（deleted=%d freed_mb=%.2f store_mb=%.2f limit_mb=%.2f）",
            deleted,
            (before - after) / BYTES_PER_MB,
            after / BYTES_PER_MB,
            self.limit_bytes / BYTES_PER_MB,
        )
