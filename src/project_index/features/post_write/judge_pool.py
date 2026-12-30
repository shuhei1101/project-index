"""判定の子プロセスの起動・依頼の受け渡し・再起動・終了。"""

import asyncio
import contextlib
import logging
import sys
import time
import traceback
from asyncio.subprocess import Process
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.post_write.types import JudgeFailedError, JudgeReply
from project_index.shared.runtime import current_record
from project_index.shared.timeouts import limit_text, timeout_limit

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Sequence

    from project_index.features.post_write.types import JudgeTask, Notice

logger = logging.getLogger(__name__)

# 判定の子プロセスの数（非機能要件『書き込みの後の通知の判定の子プロセスの数』）
JUDGE_PROCESSES = 2
_COMMAND = (sys.executable, "-m", "project_index.features.post_write.judge_worker")

__all__ = ["JUDGE_PROCESSES", "JudgePool"]


@dataclass(slots=True)
class _Slot:
    """判定の子プロセスを 1 つ持つ枠（まだ起動していないときは `None`）。"""

    process: Process | None = None


class JudgePool:
    """決まった数の判定の子プロセスを常駐させ、空いている 1 つに 1 件ずつ判定を依頼する。

    サーバーのプロセスで検索の計算が続く間も、フックが待つ上限の中で応答するため、判定を別のプロセスで実行する。

    全てのメソッドは、アプリのイベントループの中で呼ぶ。
    """

    def __init__(
        self,
        *,
        size: int = JUDGE_PROCESSES,
        command: Sequence[str] = _COMMAND,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._command = command
        self._clock = clock
        self._slots = [_Slot() for _ in range(size)]
        self._idle: asyncio.Queue[_Slot] = asyncio.Queue()
        for slot in self._slots:
            self._idle.put_nowait(slot)
        # 完了まで参照を保持する、起動と受け渡しのタスク
        self._tasks: set[asyncio.Task[object]] = set()
        # 終了を始めたか（始めた後は、空きを待っていた依頼を受け渡さない）
        self._closing = False

    def start(self) -> None:
        """全ての枠の子プロセスの起動を始め、完了を待たずに戻る。"""
        for _ in self._slots:
            self._create_task(self._launch_idle())

    async def judge(self, task: JudgeTask) -> Notice | None:
        """空いている子プロセスに判定を依頼し、結果を返却する。全て使用中なら空くまで待つ。"""
        queued_at = self._clock()
        slot = await self._idle.get()
        if self._closing:
            # 枠を戻して、次に待っている依頼も終わらせる
            self._idle.put_nowait(slot)
            message = "判定の子プロセスを終了しています"
            raise JudgeFailedError(message)
        started_at = self._clock()
        record = current_record()
        if record is not None:
            record.state = "running"
            record.slot_wait += started_at - queued_at
        try:
            # 取り消されても受け渡しは完了まで動かし、次の依頼に前の結果を残さない
            answer = await asyncio.shield(self._create_task(self._exchange(slot, task)))
        finally:
            if record is not None:
                record.state = "waiting"
                record.elapsed += self._clock() - started_at
        if isinstance(answer, JudgeFailedError):
            raise answer
        return answer

    async def close(self) -> None:
        """判定の完了を待たずに全ての子プロセスを終わらせ、終了を回収する。"""
        self._closing = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        for slot in self._slots:
            await _discard(slot)

    def _create_task[T](self, work: Coroutine[object, object, T]) -> asyncio.Task[T]:
        """タスクを作り、完了まで参照を保持する。"""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _launch_idle(self) -> None:
        """空いている枠を 1 つ取り、子プロセスが無ければ起動して戻す。"""
        slot = await self._idle.get()
        try:
            await self._ensure_running(slot)
        except OSError:
            # 枠を子プロセスが無いまま戻し、次の判定の前に起動する
            logger.exception("判定の子プロセスを起動できない")
        finally:
            self._idle.put_nowait(slot)

    async def _exchange(self, slot: _Slot, task: JudgeTask) -> Notice | JudgeFailedError | None:
        """依頼を 1 件受け渡して枠を戻す。取り消された判定の例外を捨てられるよう、失敗は値で返す。"""
        try:
            reply = await self._request(slot, task.model_dump_json().encode() + b"\n")
        except JudgeFailedError as error:
            return error
        except Exception:  # noqa: BLE001
            # 残りの出力を次の依頼の結果にしないよう、子プロセスを片付ける
            detail = traceback.format_exc()
            await _discard(slot)
            return JudgeFailedError(detail)
        finally:
            self._idle.put_nowait(slot)
        return reply.notice if reply.error is None else JudgeFailedError(reply.error)

    async def _request(self, slot: _Slot, line: bytes) -> JudgeReply:
        """依頼の 1 行を書き込み、結果の 1 行を受け取る。"""
        process = await self._ensure_running(slot)
        if not await _write(process, line):
            # 子プロセスが既に終了している: 再起動して 1 回のみ再び書き込む
            await _discard(slot)
            process = await self._ensure_running(slot)
            await _write(process, line)
        answer = await process.stdout.readline() if process.stdout is not None else b""
        # 行が返却されずに出力が閉じた: 判定の途中で終了した
        if not answer:
            code = await _discard(slot)
            message = f"判定の子プロセスが終了しました（終了コード {code}）"
            raise JudgeFailedError(message)
        return JudgeReply.model_validate_json(answer)

    async def _ensure_running(self, slot: _Slot) -> Process:
        """枠の子プロセスを返す。無いか終了していれば起動する。"""
        if slot.process is not None and slot.process.returncode is None:
            return slot.process
        await _discard(slot)
        # 端末の割り込みを子プロセスに届けないよう、別のセッションで起動する
        slot.process = await asyncio.create_subprocess_exec(
            *self._command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        return slot.process


async def _write(process: Process, line: bytes) -> bool:
    """標準入力に 1 行を書き込み、子プロセスが受け取れる状態だったかを返す。"""
    stdin = process.stdin
    if stdin is None:
        return False
    try:
        stdin.write(line)
        await stdin.drain()
    except ConnectionError:
        return False
    # 終了した子プロセスへの書き込みは、例外が出ずに標準入力が閉じるのみの場合がある
    return not stdin.is_closing()


async def _discard(slot: _Slot) -> int | None:
    """枠の子プロセスを終わらせて回収し、終了コードを返す（無ければ `None`）。"""
    process = slot.process
    if process is None:
        return None
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    seconds, key = timeout_limit("process_stop_sec")
    try:
        # 残りの出力を読み捨てて、パイプを閉じる
        async with asyncio.timeout(seconds):
            await process.communicate()
    except TimeoutError:
        # 強制終了に応答しない: 待たずに枠を空にする
        logger.warning(
            "子プロセスが強制終了に応答しない（PID: %s・%s）",
            process.pid,
            limit_text(seconds, key),
        )
    slot.process = None
    return process.returncode
