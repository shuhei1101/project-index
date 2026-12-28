"""commit のファイルの blob の内容の、書き出さない読み取り。"""

from __future__ import annotations

import contextlib
import logging
import os
import select
import subprocess
import threading
import time
import weakref
from typing import TYPE_CHECKING

from project_index.integrations.git import GIT_ENV, GitError
from project_index.shared.child_env import child_process_env
from project_index.shared.child_process import stop_process
from project_index.shared.deadline import Deadline, stop_limits, wait_limit
from project_index.shared.timeouts import limit_text, timeout_limit

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

# 1 回の読み取りで受け取るバイト数の上限
_READ_CHUNK = 65536

_COMMAND = ["git", "cat-file", "--batch"]


class _ProcessExitedError(Exception):
    """1 往復の途中で `git cat-file --batch` が終わったこと。"""


class _ResponseReader:
    """1 往復の応答を、上限までに届いた分だけ標準出力から読み取る。"""

    def __init__(self, descriptor: int, deadline: Deadline) -> None:
        self._descriptor = descriptor
        self._deadline = deadline
        self._poll = select.poll()
        self._poll.register(descriptor, select.POLLIN)
        # 読み取ったが、まだ取り出していない分
        self._buffer = bytearray()

    def line(self) -> bytes:
        """改行までを取り出す（改行は除く）。"""
        while (end := self._buffer.find(b"\n")) < 0:
            self._fill()
        return self._take(end + 1)[:-1]

    def exactly(self, size: int) -> bytes:
        """指定したバイト数を取り出す。"""
        while len(self._buffer) < size:
            self._fill()
        return self._take(size)

    def _take(self, size: int) -> bytes:
        """読み取った分の先頭を取り出す。"""
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data

    def _fill(self) -> None:
        """読み取れるまで待って追加する（上限を超えたら `TimeoutError`）。"""
        if not self._poll.poll(self._deadline.remaining() * 1000):
            raise TimeoutError
        data = os.read(self._descriptor, _READ_CHUNK)
        # 空: 子プロセスが終わっている
        if not data:
            raise _ProcessExitedError
        self._buffer += data


class BlobReader:
    """1 つのリポジトリの `git cat-file --batch` を 1 本だけ動かし続け、blob の SHA から内容を返す。"""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        # 初めての読み取りで起動する
        self._process: subprocess.Popen[bytes] | None = None
        # 1 往復の書き込みと読み取りを 1 つのスレッドだけが行う
        self._lock = threading.Lock()

    def read_bytes(self, blob: str) -> bytes | None:
        """blob の内容をバイト列で返す（リポジトリに無い SHA は `None`）。"""
        with self._lock:
            try:
                return self._exchange(blob)
            except _ProcessExitedError:
                # 子プロセスが終わっていた: 起動し直して 1 回だけやり直す
                self._stop()
            try:
                return self._exchange(blob)
            except _ProcessExitedError as error:
                self._stop()
                raise GitError(_COMMAND[1:], -1, "git cat-file --batch が終了しました") from error

    def read_text(self, blob: str) -> str | None:
        """blob の内容を UTF-8 の文字列で返す（無い SHA と UTF-8 で読めない内容は `None`）。"""
        data = self.read_bytes(blob)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def close(self) -> None:
        """子プロセスを止める。"""
        with self._lock:
            self._stop()

    def _exchange(self, blob: str) -> bytes | None:
        """子プロセスへ SHA を 1 行送り、見出しと内容を読む（`_lock` の中で呼ぶ）。"""
        process = self._running()
        stdin, stdout = process.stdin, process.stdout
        if stdin is None or stdout is None:
            raise _ProcessExitedError
        # 応答の上限を持つ要求の中では、上限までの残りの時間に収める
        seconds, key = wait_limit(*timeout_limit("git_sec"))
        deadline = Deadline(limit_sec=seconds, started=time.monotonic(), key=key)
        reader = _ResponseReader(stdout.fileno(), deadline)
        try:
            stdin.write(f"{blob}\n".encode())
            stdin.flush()
            fields = reader.line().decode().split()
            # `{SHA} missing`: リポジトリに無い SHA
            if len(fields) < 3 or fields[1] == "missing":  # noqa: PLR2004
                return None
            data = reader.exactly(int(fields[2]))
            # 内容の後の改行を読み捨てる
            reader.exactly(1)
        except TimeoutError as error:
            # 応答しない子プロセスは強制終了し、次の読み取りで起動し直す
            self._process = None
            stop_process(process)
            text = limit_text(seconds, key)
            logger.warning(
                "git が待ち時間の上限を超えた（引数: %s・cwd: %s・%s）",
                _COMMAND[1:],
                self.repo_root,
                text,
            )
            raise GitError(
                _COMMAND[1:],
                -1,
                f"{text} を超えたため止めました",
                timed_out=True,
                limit_sec=seconds,
                limit_key=key,
            ) from error
        except OSError as error:
            raise _ProcessExitedError from error
        return data

    def _running(self) -> subprocess.Popen[bytes]:
        """動いている子プロセスを返す（無いか終わっていれば起動する）。"""
        if self._process is None or self._process.poll() is not None:
            self._stop()
            self._process = subprocess.Popen(  # noqa: S603
                _COMMAND,
                cwd=self.repo_root,
                env=child_process_env(GIT_ENV),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            # 読み取りが捨てられたときも子プロセスを止める
            weakref.finalize(self, _terminate, self._process)
        return self._process

    def _stop(self) -> None:
        """子プロセスがあれば止めて `None` にする（`_lock` の中で呼ぶ）。"""
        process = self._process
        self._process = None
        if process is not None:
            _terminate(process)


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """子プロセスの標準入力を閉じて終わりを待ち（上限を超えたら止める）、標準出力を閉じる。"""
    # 既に終わった子プロセスのパイプは閉じられない
    with contextlib.suppress(OSError):
        if process.stdin is not None:
            process.stdin.close()
    try:
        process.wait(timeout=stop_limits()[0])
    except subprocess.TimeoutExpired:
        stop_process(process)
    if process.stdout is not None:
        process.stdout.close()
