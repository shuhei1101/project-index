"""端末の設定の行ごとの読み込みの進み具合と、読み込みを待つ要求。"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import TYPE_CHECKING

from project_index.features.settings.types import SourceStatus
from project_index.shared.deadline import source_load_deadline
from project_index.shared.errors import SourceLoadingError
from project_index.shared.paths import match_glob, normalize_path
from project_index.shared.timeouts import limit_text

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from project_index.features.settings.types import SourceEntry
    from project_index.shared.background import BackgroundGate
    from project_index.shared.deadline import Deadline

# 待っている行が None の待ち手は、全ての行の読み込み（_ready）を待つ
type _Waiter = tuple[asyncio.AbstractEventLoop, asyncio.Future[None], frozenset[int] | None]


class RowWaiters:
    """端末の設定の行ごとの読み込みの進み具合と、読み込みを待つ要求を持つ。"""

    def __init__(
        self, *, loading: bool = False, on_waiting: Callable[[], None] | None = None
    ) -> None:
        self._lock = threading.Lock()
        self._ready = threading.Event()
        if not loading:
            self._ready.set()
        self._rows: list[SourceEntry] = []
        self._rows_done: list[threading.Event] = []
        self._rows_started: list[bool] = []
        self._requested: list[int] = []
        self._on_waiting = on_waiting
        self._waiters: list[_Waiter] = []

    @property
    def loading(self) -> bool:
        """全ての行の初回の読み込みが終わっていなければ `True`。"""
        return not self._ready.is_set()

    async def wait_for(
        self,
        *,
        ids: Sequence[str] | None = None,
        cwd: str | None = None,
        every: bool = False,
    ) -> None:
        """要求が指す配信元の行の読み込みだけを、スレッドを持たずに待つ。"""
        if self._ready.is_set() or (ids is None and cwd is None and not every):
            return
        deadline = source_load_deadline()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        with self._lock:
            if self._ready.is_set():
                return
            pending: frozenset[int] | None = None
            # 行が決まる前（start の前）は、全ての行の読み込みを待つ
            if self._rows_done:
                rows = range(len(self._rows)) if every else self._target_rows(ids, cwd)
                pending = frozenset(index for index in rows if not self._rows_done[index].is_set())
                if not pending:
                    return
                self._request(pending)
            waiter: _Waiter = (loop, future, pending)
            self._waiters.append(waiter)
        if self._on_waiting is not None:
            self._on_waiting()
        try:
            async with asyncio.timeout(deadline.remaining()):
                await future
        except TimeoutError:
            # 読み込みは止めずに続け、待っている行の並びからも除外しない
            self._forget(waiter)
            raise self._loading_error(pending, deadline) from None
        except asyncio.CancelledError:
            self._forget(waiter)
            raise

    def _forget(self, waiter: _Waiter) -> None:
        """待つのをやめた待ち手を除外する。"""
        with self._lock, contextlib.suppress(ValueError):
            self._waiters.remove(waiter)

    def _loading_error(self, rows: frozenset[int] | None, deadline: Deadline) -> SourceLoadingError:
        """読み込みの済んでいない行の ID（`id` が無ければ `config`）を並べたエラーを作る（送らない）。"""
        with self._lock:
            indexes = range(len(self._rows)) if rows is None else sorted(rows)
            sources = [
                self._rows[index].id or ", ".join(self._rows[index].config)
                for index in indexes
                if not self._rows_done[index].is_set()
            ]
        return SourceLoadingError(
            message=(
                f"配信元 {', '.join(sources)} を読み込み中です"
                f"（上限 {limit_text(deadline.limit_sec, deadline.key)}）"
            ),
            next_steps=["時間を空けて同じ呼び出しを再実行してください"],
            sources=sources,
            limit_sec=deadline.limit_sec,
            limit_key=deadline.key,
        )

    def start(self, rows: Sequence[SourceEntry], *, started: bool) -> None:
        """読み込む行を差し替え、行ごとの読み込みの済みと読み始めたマーカーを作り直す。"""
        with self._lock:
            self._rows = list(rows)
            self._rows_done = [threading.Event() for _ in self._rows]
            self._rows_started = [started for _ in self._rows]

    def rows(self) -> list[SourceEntry]:
        """今の行の並びのコピーを返す。"""
        with self._lock:
            return list(self._rows)

    def next_row(self) -> int | None:
        """次に読み込む行を選び、読み始めたマーカーを付ける。待っている要求が指す行を先にし、無ければ位置の順。"""
        with self._lock:
            candidates: list[int] = [*self._requested, *range(len(self._rows))]
            for index in candidates:
                if not self._rows_started[index]:
                    self._rows_started[index] = True
                    return index
        return None

    def row_unit(
        self, index: int, gate: BackgroundGate
    ) -> Callable[[], contextlib.AbstractContextManager[None]]:
        """行の読み込みの 1 件を包む文脈を返す関数を作る（要求が待つ行は休ませない）。"""

        def requested() -> bool:
            with self._lock:
                return index in self._requested

        @contextlib.contextmanager
        def unit() -> Generator[None]:
            # 要求が待っている行: 休まずに読み込む
            if requested():
                yield
                return
            # 要求が待っていない行: 要求の応答中だけ 1 件ずつ進めて休み、要求が待ち始めたら休みを終える
            with gate.background(), gate.yield_unit(urgent=requested):
                yield

        return unit

    def finish_row(self, index: int) -> None:
        """行の読み込みの済みを立て、待っている行が全て済んだ待ち手を済ませる。"""
        self._rows_done[index].set()
        self._finish_waiters(every=False)

    def release(self) -> None:
        """全ての行と読み込みの済みを立て、待っている待ち手を全て済ませる。"""
        for done in self._rows_done:
            done.set()
        self._ready.set()
        self._finish_waiters(every=True)

    def wait_id(self, source_id: str) -> None:
        """読み込みの間に、まだ読み込んでいない行の ID を引いた場合、その行の読み込みを待つ。"""
        if self._ready.is_set():
            return
        with self._lock:
            if not self._rows_done:
                return
            pending = frozenset(
                index for index in self._id_rows(source_id) if not self._rows_done[index].is_set()
            )
            self._request(pending)
        deadline = source_load_deadline()
        for index in sorted(pending):
            if not self._rows_done[index].wait(timeout=deadline.remaining()):
                raise self._loading_error(pending, deadline)

    def loading_statuses(self, statuses: list[SourceStatus]) -> list[SourceStatus]:
        """読み込みの済んだ行の状態と、読み込みが終わっていない行の `loading` を `sources[]` の順に返す。"""
        rows = self.rows()
        by_index = {status.index: status for status in statuses}
        return [
            by_index.get(index)
            or SourceStatus(
                id=entry.id or f"sources[{index}]",
                index=index,
                status="loading",
                config=tuple(entry.config),
            )
            for index, entry in enumerate(rows)
        ]

    def _target_rows(self, ids: Sequence[str] | None, cwd: str | None) -> list[int]:
        """ID か作業場所が指す行の位置を返す（`_lock` の中で呼ぶ）。"""
        if ids is not None:
            found: set[int] = set()
            for source_id in ids:
                found.update(self._id_rows(source_id))
            return sorted(found)
        if cwd is None:
            return []
        path = normalize_path(cwd)
        matched = [
            index
            for index, entry in enumerate(self._rows)
            if match_glob(path, [*(entry.scope.write or []), *entry.scope.read])
        ]
        # ワークツリーの照合は設定を読み込むまでできないため、当たる行が無ければ全ての行
        return matched or list(range(len(self._rows)))

    def _id_rows(self, source_id: str) -> list[int]:
        """ID を指す行の位置。その ID の行が無ければ、ID を持たない行の全て。"""
        rows = [index for index, entry in enumerate(self._rows) if entry.id == source_id]
        if rows:
            return rows
        return [index for index, entry in enumerate(self._rows) if entry.id is None]

    def _request(self, rows: frozenset[int]) -> None:
        """待っている行を、先に読み込む行の並びの後ろへ足す（`_lock` の中で呼ぶ）。"""
        for index in sorted(rows):
            if index not in self._requested:
                self._requested.append(index)

    def _finish_waiters(self, *, every: bool) -> None:
        """待っている行が全て済んだ待ち手（`every` なら全て）の Future を済ませる。"""
        with self._lock:
            finished = [
                waiter
                for waiter in self._waiters
                if every
                or (
                    waiter[2] is not None
                    and all(self._rows_done[index].is_set() for index in waiter[2])
                )
            ]
            self._waiters = [waiter for waiter in self._waiters if waiter not in finished]
        for loop, future, _ in finished:
            if loop.is_closed():
                continue
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_finish, future)


def _finish(future: asyncio.Future[None]) -> None:
    """済んでいない Future を済ませる。"""
    if not future.done():
        future.set_result(None)
