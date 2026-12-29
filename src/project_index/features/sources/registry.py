"""配信元の一覧と再読み込み。"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from project_index.features.sources.builtin import load_builtin_source
from project_index.features.sources.registry_status import (
    SourceRows,
    place_row,
    row_at,
    settle_row,
)
from project_index.features.sources.reload_rows import (
    current_commit,
    load_row,
    previous_rows,
    rebuild_rows,
)
from project_index.features.sources.retry_queue import RetryQueue
from project_index.features.sources.row_waiters import RowWaiters
from project_index.features.sources.schema_ref import terminal_lookup
from project_index.features.sources.service import load_source
from project_index.shared.background import BackgroundGate
from project_index.shared.deadline import request_limits
from project_index.shared.errors import (
    ProjectIndexError,
    SourceNotServedError,
    UnknownSourceError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.settings.types import SourceEntry, SourceStatus, TerminalConfig
    from project_index.features.sources.reload_rows import LoadedRow, RebuiltRows
    from project_index.features.sources.schema_ref import SchemaRefLookup
    from project_index.features.sources.types import ExclusionCheck, ServedSource

logger = logging.getLogger(__name__)

__all__ = ["LOAD_WORKERS", "SourceRegistry", "load_source"]

# 起動の後の `load` が同時に読み込む行の数の上限（非機能要件の同時に読み込む行の数）
LOAD_WORKERS = 10


class SourceRegistry:
    """配信中の配信元と状態を持ち、再読み込みで一覧ごと差し替える。"""

    def __init__(
        self,
        on_rebuilt: Callable[[ServedSource], None] | None = None,
        *,
        loading: bool = False,
        on_waiting: Callable[[], None] | None = None,
        gate: BackgroundGate | None = None,
        exclusion_check: ExclusionCheck,
    ) -> None:
        # 文書の行の `search_exclude` の検査。配信元の読み込みと、作業場所の配信元の読み込みへ指定する
        self.exclusion_check = exclusion_check
        self._snapshot: tuple[dict[str, ServedSource], list[SourceStatus]] = ({}, [])
        self._reload_lock = threading.Lock()
        self._entries: dict[str, tuple[SourceEntry, int]] = {}
        # 最後に再読み込みした端末の設定から作った、参照先の配信元の引き当て
        self._lookup: SchemaRefLookup | None = None
        self._on_rebuilt = on_rebuilt
        # 行ごとの読み込みの進み具合と、読み込みを待つ要求
        self._row_waiters = RowWaiters(loading=loading, on_waiting=on_waiting)
        # 起動の読み込みで、要求が待っていない行を要求の応答中に休ませる関所
        self.gate = gate if gate is not None else BackgroundGate()
        # 裏のスレッドで default_ref の commit を確認している配信元の ID
        self._refreshing: set[str] = set()
        self._refreshing_lock = threading.Lock()
        # 最後に読み込んだ端末の設定から作った組み込みの配信元（加えないときは None）
        self._builtin: ServedSource | None = None
        # 一時的に失敗した行の再試行
        self._retries = RetryQueue(self._retry_row)
        # 端末の設定の行を読み直すたびに増やす世代（再試行の読み込みの間に行が変わったかの確認に使用する）
        self._generation = 0

    @property
    def loading(self) -> bool:
        """全ての行の初回の読み込みが終わっていなければ `True`。"""
        return self._row_waiters.loading

    async def wait_loaded(self) -> None:
        """全ての行の初回の読み込みが終わるまで、スレッドを持たずに待つ。"""
        await self.wait_for(every=True)

    async def wait_for(
        self,
        *,
        ids: Sequence[str] | None = None,
        cwd: str | None = None,
        every: bool = False,
    ) -> None:
        """要求が指す配信元の行の読み込みだけを、スレッドを持たずに待つ。"""
        await self._row_waiters.wait_for(ids=ids, cwd=cwd, every=every)

    def load(self, terminal: TerminalConfig) -> None:
        """起動のときに、端末の設定の行を 1 つずつ読み込み、読み込み終えた行から配信する。"""
        self._row_waiters.start(terminal.sources, started=False)
        try:
            self._builtin = self._load_builtin(terminal)
            # ほかの配信元のスキーマの参照先は端末の設定から引き、行の読み込みを待たない
            lookup = terminal_lookup(terminal)
            with self._reload_lock:
                self._lookup = lookup
            workers = min(LOAD_WORKERS, len(terminal.sources))
            if workers:
                with ThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix="project-index-loading"
                ) as executor:
                    futures = [executor.submit(self._load_rows, lookup) for _ in range(workers)]
                    for future in futures:
                        future.result()
            sources, statuses = self._snapshot
            logger.info(
                "配信元を再読み込みした（配信中: %s・外した数: %s）",
                list(sources),
                sum(1 for status in statuses if status.status == "not_served"),
            )
        finally:
            self._row_waiters.release()

    def _load_rows(self, lookup: SchemaRefLookup) -> None:
        """読み始めていない行が無くなるまで、次の行を選んで読み込む（読み込みのスレッドの 1 つ）。"""
        rows = self._row_waiters.rows()
        while (index := self._row_waiters.next_row()) is not None:
            entry = rows[index]
            unit = self._row_waiters.row_unit(index, self.gate)
            loaded = load_row(entry, index, lookup, unit, self.exclusion_check)
            with self._reload_lock:
                self._put_row(entry, index, loaded)
                if loaded[1].retry_reason is not None:
                    self._retries.add(index)
            self._row_waiters.finish_row(index)

    def _rows(self) -> SourceRows:
        """今の一覧の、配信中の配信元・行の対応・状態の組を返す。"""
        return SourceRows(self._snapshot[0], self._entries, self._snapshot[1])

    def _put_row(
        self, entry: SourceEntry, index: int, loaded: LoadedRow, *, rebuilt: bool = False
    ) -> ServedSource | None:
        """読み込んだ行を今の一覧に反映し、採用した配信元を返す（`_reload_lock` の中で呼ぶ）。

        `rebuilt` は、新しい配信元を採用したときに、組み立て直した後の処理を呼ぶか。
        """
        served, status = settle_row(*row_at(self._rows(), index), *loaded)
        rows, dropped = place_row(self._rows(), entry, index, served, status)
        self._entries = rows.entries
        self._snapshot = (rows.sources, rows.statuses)
        # 差し替えた配信元か除外した行の文書をキャッシュに残さないよう、新しい配信元で破棄させる
        adopted = served is not None and served is loaded[0]
        if served is not None and adopted and (rebuilt or dropped) and self._on_rebuilt is not None:
            self._on_rebuilt(served)
        return served

    def _retry_row(self, index: int) -> bool:
        """一時的に失敗した行を再度読み込んで一覧に反映し、再試行を続けるかを返す。"""
        with self._reload_lock:
            generation = self._generation
            rows = self._row_waiters.rows()
            _, status = row_at(self._rows(), index)
            lookup = self._lookup
        # 待つ間に行が変わり、再試行の対象でなくなった
        if lookup is None or index >= len(rows) or status is None or status.retry_reason is None:
            return False
        unit = self._row_waiters.row_unit(index, self.gate)
        # 読み込みの間はロックを持たず、ほかの契機と要求を待たせない
        served, status = load_row(rows[index], index, lookup, unit, self.exclusion_check)
        with self._reload_lock:
            # 読み込みの間に行を読み直した: 結果を破棄する（再試行の対象は、新しい一覧から決めてある）
            if self._generation != generation:
                return False
            self._put_row(rows[index], index, (served, status), rebuilt=True)
        if status.retry_reason is not None:
            logger.warning(
                "配信元の再試行に一時的に失敗した（%s・%s）", status.id, status.retry_reason
            )
        elif served is not None:
            logger.info("一時的に失敗した配信元を配信に戻した（%s）", status.id)
        return status.retry_reason is not None

    def stop_retries(self) -> None:
        """待っている再試行を取り消し、裏のスレッドを終える。"""
        self._retries.stop()

    def reload(self, terminal: TerminalConfig) -> list[SourceStatus]:
        """端末の設定の全行を再読み込みし、一覧を差し替える。"""
        try:
            with self._reload_lock:
                builtin = self._load_builtin(terminal)
                # ほかの配信元のスキーマの参照先は、再読み込みする端末の設定から引く
                lookup = terminal_lookup(terminal)
                rebuilt = rebuild_rows(
                    terminal,
                    lookup,
                    self.exclusion_check,
                    previous_rows(self._row_waiters.rows(), self._rows()),
                    reuse=False,
                )
                self._replace(terminal, lookup, builtin, rebuilt)
                logger.info(
                    "配信元を再読み込みした（配信中: %s・外した数: %s）",
                    list(rebuilt.sources),
                    sum(1 for status in rebuilt.statuses if status.status == "not_served"),
                )
                return rebuilt.statuses
        finally:
            self._row_waiters.release()

    def reload_changed(self, terminal: TerminalConfig) -> list[SourceStatus]:
        """前に読んだ行と同じ行は今の配信元を使い回し、変わった行だけを読み込んで一覧を差し替える。"""
        try:
            with self._reload_lock:
                builtin = self._load_builtin(terminal)
                lookup = terminal_lookup(terminal)
                rebuilt = rebuild_rows(
                    terminal,
                    lookup,
                    self.exclusion_check,
                    previous_rows(self._row_waiters.rows(), self._rows()),
                )
                self._replace(terminal, lookup, builtin, rebuilt)
                logger.info(
                    "変わった行の配信元を再読み込みした（読んだ行: %s・配信中: %s）",
                    rebuilt.loaded,
                    list(rebuilt.sources),
                )
                return rebuilt.statuses
        finally:
            self._row_waiters.release()

    def _replace(
        self,
        terminal: TerminalConfig,
        lookup: SchemaRefLookup,
        builtin: ServedSource | None,
        rebuilt: RebuiltRows,
    ) -> None:
        """読み直した行で一覧を差し替える（`_reload_lock` の中で呼ぶ）。"""
        self._entries = rebuilt.entries
        self._lookup = lookup
        self._snapshot = (rebuilt.sources, rebuilt.statuses)
        # 組み込みの配信元も、一覧と同じ時点で入れ替える（例外のときはどちらも差し替えない）
        self._builtin = builtin
        self._row_waiters.start(terminal.sources, started=True)
        self._generation += 1
        # 待っている再試行を取り消し、新しい一覧で一時的に失敗した行だけを対象にする
        self._retries.replace(
            status.index for status in rebuilt.statuses if status.retry_reason is not None
        )

    def get(self, source_id: str) -> ServedSource:
        """配信中の配信元を ID で引く。読み込んでいない行の ID は、その行の読み込みを待つ。"""
        if source_id not in self._snapshot[0]:
            self._row_waiters.wait_id(source_id)
        sources, statuses = self._snapshot
        if source_id in sources:
            return self._refresh(sources[source_id])
        for status in statuses:
            if status.id == source_id and status.status in ("not_served", "disabled"):
                disabled = status.status == "disabled"
                reason = (
                    "無効です"
                    if disabled
                    else "; ".join(f"{v.path}: {v.rule}" for v in status.errors)
                )
                raise SourceNotServedError(
                    message=f"{source_id} は配信していません（{reason}）",
                    violations=status.errors,
                    disabled=disabled,
                )
        raise UnknownSourceError(message=f"配信元 {source_id} はありません", source_id=source_id)

    def _refresh(self, source: ServedSource) -> ServedSource:
        """`default_ref` が進んでいれば、その配信元だけを組み立て直して差し替える（要求の応答の上限で止めない）。"""
        # 再試行中の配信元は commit を確認しない（次の再試行が最新の commit を読む）
        if source.config_commit is None or self._retrying(source.id):
            return source
        current = current_commit(source)
        if current is None or current == source.config_commit:
            return source
        with self._reload_lock, request_limits(None):
            latest = self._snapshot[0].get(source.id)
            served = None if latest is None else self._rebuild(latest, current)
        # 配信を停止した（待つ間にほかの要求が停止した場合を含む）: 今の状態の例外にする
        return self.get(source.id) if served is None else served

    def _rebuild(self, source: ServedSource, current: str) -> ServedSource | None:
        """配信中の配信元を `default_ref` の今の commit で組み立て直す（`_reload_lock` の中で呼ぶ）。"""
        # 待つ間にほかの要求が組み立て直したか、一時的に失敗した: 続けて読み込まない
        if source.config_commit == current or self._retrying(source.id):
            return source
        entry, index = self._entries[source.id]
        loaded, status = load_source(
            entry, index=index, lookup=self._lookup, exclusion_check=self.exclusion_check
        )
        served = self._put_row(entry, index, (loaded, status), rebuilt=True)
        reason = status.retry_reason
        if reason is not None:
            self._retries.add(index)
            logger.warning(
                "default_ref の更新の読み込みに一時的に失敗した（%s・%s）", source.id, reason
            )
        else:
            logger.info(
                "default_ref が進んだので配信元を組み立て直した（%s・%s → %s）",
                source.id,
                source.config_commit,
                current,
            )
        return served

    def _retrying(self, source_id: str) -> bool:
        """配信元が再試行の対象か。"""
        return any(item.id == source_id and item.retry_reason for item in self._snapshot[1])

    def refresh_later(self, source_ids: Sequence[str]) -> list[threading.Thread]:
        """配信元ごとの `default_ref` の確認と組み立て直しを裏のスレッドで実行し、待たずに戻る。"""
        sources = self._snapshot[0]
        starting: list[str] = []
        with self._refreshing_lock:
            for source_id in dict.fromkeys(source_ids):
                source = sources.get(source_id)
                # 確認中・配信していない・Git でない配信元は、新しく確認しない
                if source_id in self._refreshing or source is None or source.config_commit is None:
                    continue
                self._refreshing.add(source_id)
                starting.append(source_id)
        threads = [
            threading.Thread(
                target=self._refresh_in_background,
                args=(source_id,),
                name=f"project-index-source-refresh-{source_id}",
                daemon=True,
            )
            for source_id in starting
        ]
        for thread in threads:
            thread.start()
        return threads

    def _refresh_in_background(self, source_id: str) -> None:
        """裏のスレッドで配信元を引き直し（`default_ref` が進んでいれば組み立て直す）、確認中から除く。"""
        try:
            self.get(source_id)
        except ProjectIndexError as error:
            logger.warning("裏の確認に失敗した（%s・%s）", source_id, error)
        finally:
            with self._refreshing_lock:
                self._refreshing.discard(source_id)

    def _load_builtin(self, terminal: TerminalConfig) -> ServedSource | None:
        """端末の設定から組み込みの配信元を作る。加えなかった理由があれば警告を書く。"""
        builtin, reason = load_builtin_source(terminal, exclusion_check=self.exclusion_check)
        if reason is not None:
            logger.warning("組み込みの配信元を加えなかった（%s）", reason)
        return builtin

    def docs_served(self) -> list[ServedSource]:
        """配信中の配信元に、組み込みの配信元を末尾に加えて返す（文書の MCP が使用する）。"""
        served = self.served()
        builtin = self._builtin
        # 組み込みの配信元があり、同じ ID の配信元が配信中に無い: 末尾に加える
        if builtin is not None and all(source.id != builtin.id for source in served):
            return [*served, builtin]
        return served

    def get_for_docs(self, source_id: str) -> ServedSource:
        """配信中の配信元か組み込みの配信元を ID で引く（文書の MCP が使用する）。"""
        builtin = self._builtin
        # 組み込みの配信元の ID: 組み込みの配信元を返す（端末の設定に同じ ID の行があれば作らない）
        if builtin is not None and builtin.id == source_id:
            return builtin
        return self.get(source_id)

    def served(self) -> list[ServedSource]:
        """配信中の配信元を `sources[]` の順に返す。"""
        sources, statuses = self._snapshot
        return [
            sources[status.id]
            for status in statuses
            if status.status == "serving" and status.id in sources
        ]

    def statuses(self) -> list[SourceStatus]:
        """`sources[]` の順の状態を返す。"""
        return self._snapshot[1]

    def statuses_with_loading(self) -> list[SourceStatus]:
        """読み込みの済んだ行の状態と、読み込みが終わっていない行の `loading` を `sources[]` の順に返す。"""
        return self._row_waiters.loading_statuses(self._snapshot[1])
