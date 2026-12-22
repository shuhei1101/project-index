from __future__ import annotations

import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest

from project_index.features.post_write.judge_pool import JUDGE_PROCESSES, JudgePool
from project_index.features.post_write.types import JudgeFailedError
from project_index.shared.runtime import ExecutionSlots
from tests.unit.project_index.features.post_write.conftest import SOURCE_FILES

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable
    from pathlib import Path

    from project_index.features.post_write.types import JudgeTask, Notice

# 子プロセスの応答と終了を待つ上限の秒数
WAIT_SEC = 30
# 依頼のパスを持つ結果を 1 行で返却する関数（偽物の子プロセスの共通の前半）
FAKE_HEAD = """
import json, os, pathlib, sys, time
folder = pathlib.Path(sys.argv[1])
def reply(line):
    notice = {"path": json.loads(line)["path"], "source": "sample",
              "action": "add_row", "files_yaml": "docs/files.yml"}
    print(json.dumps({"notice": notice}), flush=True)
"""
# 依頼を受け取ったら記録し、合図のファイルができるまで待って返却する
GATED = """
for line in sys.stdin:
    with (folder / "entered").open("a") as entered:
        entered.write(str(os.getpid()) + "\\n")
    while not (folder / "gate").exists():
        time.sleep(0.01)
    reply(line)
"""
# 1 回目の依頼を受け取ったら何も返却せずに終わり、起動し直した後は返却する
EXITS_ONCE = """
for line in sys.stdin:
    if not (folder / "failed").exists():
        (folder / "failed").touch()
        sys.exit(3)
    reply(line)
"""
# 1 回目の依頼に不正な行を返却し、起動し直した後は返却する
INVALID_ONCE = """
for line in sys.stdin:
    if not (folder / "failed").exists():
        (folder / "failed").touch()
        print(BAD_LINE, flush=True)
        reply(line)
        continue
    reply(line)
"""


def _fake(folder: Path, body: str) -> tuple[str, ...]:
    """偽物の子プロセスのコマンドを返す。"""
    return (sys.executable, "-c", FAKE_HEAD + body, str(folder))


@asynccontextmanager
async def _pool(
    *, size: int = JUDGE_PROCESSES, command: tuple[str, ...] | None = None
) -> AsyncGenerator[JudgePool]:
    """判定の子プロセスの一式を作り、抜けるときに終了する。"""
    pool = JudgePool(size=size) if command is None else JudgePool(size=size, command=command)
    try:
        async with asyncio.timeout(WAIT_SEC):
            yield pool
    finally:
        await pool.close()


def _processes(pool: JudgePool) -> list[asyncio.subprocess.Process]:
    """動いている子プロセスを返す。"""
    slots = pool._slots
    return [
        slot.process
        for slot in slots
        if slot.process is not None and slot.process.returncode is None
    ]


async def _until(condition: Callable[[], bool]) -> None:
    """条件が真になるまで待つ。"""
    while not condition():  # noqa: ASYNC110
        await asyncio.sleep(0.01)


def _entered(folder: Path) -> list[int]:
    """依頼を受け取った子プロセスの PID を、受け取った順に返す。"""
    path = folder / "entered"
    return [int(line) for line in path.read_text().splitlines()] if path.exists() else []


def _alive(pid: int) -> bool:
    """プロセスが存在するか。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_judge_pool_start() -> None:
    """決まった数の子プロセスを起動する（正常系）。"""

    # 準備
    async def scenario() -> int:
        async with _pool() as pool:
            pool.start()
            await _until(lambda: len(_processes(pool)) == JUDGE_PROCESSES)
            return len(_processes(pool))

    # 実行
    started = asyncio.run(scenario())
    # 検証
    assert started == 2


def test_judge_pool_judge(source_root: Path, make_task: Callable[..., JudgeTask]) -> None:
    """子プロセスの判定を返却し、時間を記録する（正常系）。"""

    # 準備
    async def scenario() -> tuple[Notice | None, float, str]:
        async with _pool() as pool:
            with ExecutionSlots().request("post_write", executor="post_write") as record:
                notice = await pool.judge(make_task(source_root, "docs/a.md"))
            return notice, record.elapsed, record.state

    # 実行
    notice, elapsed, state = asyncio.run(scenario())
    # 検証
    assert notice is not None
    assert notice.action == "update_row"
    assert elapsed > 0
    assert state == "waiting"


def test_judge_pool_judge_when_busy(tmp_path: Path, make_task: Callable[..., JudgeTask]) -> None:
    """全て使用中なら空くまで待つ（正常系）。"""
    # 準備
    task = make_task(tmp_path, "docs/a.md")

    async def scenario() -> tuple[bool, Notice | None, float]:
        async with _pool(command=_fake(tmp_path, GATED)) as pool:
            busy = [asyncio.create_task(pool.judge(task)) for _ in range(JUDGE_PROCESSES)]
            await _until(lambda: len(_entered(tmp_path)) == JUDGE_PROCESSES)
            with ExecutionSlots().request("post_write", executor="post_write") as record:
                extra = asyncio.create_task(pool.judge(task))
                await asyncio.sleep(0.1)
                done_before = extra.done()
                (tmp_path / "gate").touch()
                notice = await extra
            await asyncio.wait(busy)
            return done_before, notice, record.slot_wait

    # 実行
    done_before, notice, slot_wait = asyncio.run(scenario())
    # 検証
    assert done_before is False
    assert notice is not None
    assert slot_wait > 0


def test_judge_pool_judge_when_cancelled_while_waiting(
    tmp_path: Path, make_task: Callable[..., JudgeTask]
) -> None:
    """空きを待つ間に取り消されたら、枠を失わない（正常系）。"""
    # 準備
    task = make_task(tmp_path, "docs/a.md")

    async def scenario() -> list[Notice | None]:
        async with _pool(command=_fake(tmp_path, GATED)) as pool:
            busy = [asyncio.create_task(pool.judge(task)) for _ in range(JUDGE_PROCESSES)]
            await _until(lambda: len(_entered(tmp_path)) == JUDGE_PROCESSES)
            extra = asyncio.create_task(pool.judge(task))
            await asyncio.sleep(0.05)
            extra.cancel()
            await asyncio.wait([extra])
            (tmp_path / "gate").touch()
            await asyncio.wait(busy)
            async with asyncio.TaskGroup() as group:
                after = [group.create_task(pool.judge(task)) for _ in range(JUDGE_PROCESSES)]
            return [item.result() for item in after]

    # 実行
    results = asyncio.run(scenario())
    # 検証
    assert len(results) == 2
    assert None not in results


def test_judge_pool_judge_when_cancelled_while_judging(
    tmp_path: Path, make_task: Callable[..., JudgeTask]
) -> None:
    """判定中に取り消されても、次の判定に前の結果を返却しない（正常系）。"""

    # 準備
    async def scenario() -> Notice | None:
        async with _pool(size=1, command=_fake(tmp_path, GATED)) as pool:
            first = asyncio.create_task(pool.judge(make_task(tmp_path, "docs/a.md")))
            await _until(lambda: len(_entered(tmp_path)) == 1)
            first.cancel()
            await asyncio.wait([first])
            second = asyncio.create_task(pool.judge(make_task(tmp_path, "docs/b.md")))
            (tmp_path / "gate").touch()
            return await second

    # 実行
    notice = asyncio.run(scenario())
    # 検証
    assert notice is not None
    assert notice.path == str(tmp_path / "docs/b.md")


def test_judge_pool_judge_when_exited(
    source_root: Path, make_task: Callable[..., JudgeTask]
) -> None:
    """終了していた子プロセスを再起動して判定する（正常系）。"""
    # 準備
    task = make_task(source_root, "docs/a.md")

    async def scenario() -> Notice | None:
        async with _pool(size=1) as pool:
            await pool.judge(task)
            process = _processes(pool)[0]
            process.send_signal(signal.SIGKILL)
            await process.wait()
            return await pool.judge(task)

    # 実行
    notice = asyncio.run(scenario())
    # 検証
    assert notice is not None
    assert notice.action == "update_row"


def test_judge_pool_judge_when_exited_while_judging(
    tmp_path: Path, make_task: Callable[..., JudgeTask]
) -> None:
    """判定の途中で終了したら例外にし、次は再起動する（異常系）。"""
    # 準備
    task = make_task(tmp_path, "docs/a.md")

    async def scenario() -> Notice | None:
        async with _pool(size=1, command=_fake(tmp_path, EXITS_ONCE)) as pool:
            with pytest.raises(JudgeFailedError, match="3"):
                await pool.judge(task)
            return await pool.judge(task)

    # 実行
    notice = asyncio.run(scenario())
    # 検証
    assert notice is not None


def test_judge_pool_judge_when_failed(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
) -> None:
    """判定の例外を伝える（異常系）。"""
    # 準備
    write_files(tmp_path, {**SOURCE_FILES, "docs/files.yml": "files: [\n"})

    async def scenario() -> None:
        async with _pool(size=1) as pool:
            await pool.judge(make_task(tmp_path, "docs/a.md"))

    # 実行・検証
    with pytest.raises(JudgeFailedError, match="YamlLoadError"):
        asyncio.run(scenario())


class _ClosedStdin:
    """書き込みで例外を出さず、閉じていると答える標準入力の偽物。"""

    def write(self, data: bytes) -> None:
        """何もしない。"""

    async def drain(self) -> None:
        """何もしない。"""

    def is_closing(self) -> bool:
        """閉じていると答える。"""
        return True

    def close(self) -> None:
        """何もしない。"""


def test_judge_pool_judge_when_exit_unnoticed(
    source_root: Path, make_task: Callable[..., JudgeTask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """終了をまだ検知していない子プロセスへの書き込みでも、再起動して判定する（正常系）。"""
    # 準備
    task = make_task(source_root, "docs/a.md")

    async def scenario() -> tuple[Notice | None, bool]:
        async with _pool(size=1) as pool:
            await pool.judge(task)
            first = _processes(pool)[0]
            monkeypatch.setattr(first, "stdin", _ClosedStdin())
            notice = await pool.judge(task)
            return notice, _processes(pool)[0].pid != first.pid

    # 実行
    notice, restarted = asyncio.run(scenario())
    # 検証
    assert notice is not None
    assert notice.action == "update_row"
    assert restarted


@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param('"x" * 70000', id="too_long"),
        pytest.param('"not json"', id="not_json"),
    ],
)
def test_judge_pool_judge_when_reply_invalid(
    tmp_path: Path, make_task: Callable[..., JudgeTask], bad_line: str
) -> None:
    """結果の行を受け取れない場合は例外にし、次は再起動する（異常系）。"""
    # 準備
    command = _fake(tmp_path, INVALID_ONCE.replace("BAD_LINE", bad_line))

    async def scenario() -> Notice | None:
        async with _pool(size=1, command=command) as pool:
            with pytest.raises(JudgeFailedError):
                await pool.judge(make_task(tmp_path, "docs/a.md"))
            return await pool.judge(make_task(tmp_path, "docs/b.md"))

    # 実行
    notice = asyncio.run(scenario())
    # 検証
    assert notice is not None
    assert notice.path == str(tmp_path / "docs/b.md")


def test_judge_pool_close(tmp_path: Path, make_task: Callable[..., JudgeTask]) -> None:
    """判定中の子プロセスも残さない（正常系）。"""

    # 準備
    async def scenario() -> list[int]:
        async with _pool(command=_fake(tmp_path, GATED)) as pool:
            pool.start()
            await _until(lambda: len(_processes(pool)) == JUDGE_PROCESSES)
            judging = asyncio.create_task(pool.judge(make_task(tmp_path, "docs/a.md")))
            await _until(lambda: len(_entered(tmp_path)) == 1)
            pids = [process.pid for process in _processes(pool)]
            # 実行
            await pool.close()
            await asyncio.wait([judging])
            return pids

    pids = asyncio.run(scenario())
    # 検証
    assert len(pids) == 2
    assert [pid for pid in pids if _alive(pid)] == []


def test_judge_pool_close_when_waiting(tmp_path: Path, make_task: Callable[..., JudgeTask]) -> None:
    """空きを待つ依頼が残っていても、子プロセスを残さない（正常系）。"""
    # 準備
    task = make_task(tmp_path, "docs/a.md")

    async def scenario() -> tuple[int, list[BaseException | None]]:
        async with _pool(size=1, command=_fake(tmp_path, GATED)) as pool:
            judging = asyncio.create_task(pool.judge(task))
            await _until(lambda: len(_entered(tmp_path)) == 1)
            waiting = [asyncio.create_task(pool.judge(task)) for _ in range(2)]
            await asyncio.sleep(0.05)
            pid = _processes(pool)[0].pid
            # 実行
            await pool.close()
            await asyncio.wait([judging, *waiting])
            return pid, [item.exception() for item in waiting]

    pid, errors = asyncio.run(scenario())
    # 検証
    assert _alive(pid) is False
    assert [type(error) for error in errors] == [JudgeFailedError, JudgeFailedError]
    assert _entered(tmp_path) == [pid]
