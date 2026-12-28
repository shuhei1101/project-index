"""子プロセスの制限時間つきの実行と、実行できるかの確認。"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from project_index.shared.child_env import child_process_env
from project_index.shared.deadline import stop_limits, wait_limit
from project_index.shared.timeouts import limit_text, log_long_wait, timeout_limit

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)

STDERR_TAIL_LINES = 5
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".ts")


@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptResult:
    """終了コード 0 で終えたスクリプトの標準出力と標準エラー。"""

    stdout: str
    stderr: str


class ScriptError(Exception):
    """スクリプトを動かせない・失敗したことを表す基底。"""

    def __init__(
        self,
        run: list[str],
        reason: str,
        *,
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(reason)
        self.run = run
        self.reason = reason
        self.exit_code = exit_code
        self.stdout = stdout
        # `ScriptFailedError` だけが持つ。標準エラー出力の全て
        self.stderr = stderr


class ScriptNotFoundError(ScriptError):
    """コマンドが見つからない。"""


class ScriptTimeoutError(ScriptError):
    """制限時間を超えた。"""


class ScriptFailedError(ScriptError):
    """終了コードが 0 以外。"""


def check_runnable(run: Sequence[str], *, cwd: Path) -> list[str]:
    """コマンドの先頭と、配信元の中のスクリプトのファイルがあるかを確かめる。"""
    command = list(run)
    if not command:
        raise ScriptNotFoundError(command, "コマンドが空です")
    head = command[0]
    # `/` を含む先頭は cwd からのパス、含まないときは PATH から引く
    # （仮想環境の Python はリンクの先を実行すると環境が変わるため、リンクはたどらない）
    resolved = os.path.abspath(cwd / head) if "/" in head and (cwd / head).exists() else None
    if resolved is None and "/" not in head:
        # PATH に無ければ、サーバーを動かしている Python の環境の bin から引く（子プロセスの PATH は変えない）
        resolved = shutil.which(head) or shutil.which(head, path=str(Path(sys.executable).parent))
    if resolved is None:
        raise ScriptNotFoundError(command, f"コマンド {head} が見つかりません")
    # cwd からの相対パスに見えるスクリプトの引数は、ファイルがあること
    for argument in command[1:]:
        if (
            PurePosixPath(argument).suffix in SCRIPT_SUFFIXES
            and not argument.startswith(("-", "/"))
            and not (cwd / argument).exists()
        ):
            raise ScriptNotFoundError(command, f"スクリプト {argument} が見つかりません")
    return [resolved, *command[1:]]


def stop_process(process: subprocess.Popen[bytes]) -> None:
    """子プロセスに終了を要求し、上限までに終了しなければ強制終了して回収する。

    `process` は `start_new_session=True` で起動した子プロセス。
    """
    grace_sec, collect_sec = stop_limits()
    for number, seconds in ((signal.SIGTERM, grace_sec), (signal.SIGKILL, collect_sec)):
        # グループの全てが終わっていれば、シグナルを送信せずに回収する
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, number)
        try:
            process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            continue
        break
    else:
        # ディスクの入出力で止まったプロセスは、入出力が終わるまで強制終了できない
        logger.warning(
            "子プロセスが強制終了に応答しない（PID: %s・%s）",
            process.pid,
            limit_text(collect_sec, timeout_limit("process_stop_sec")[1]),
        )
    # 別のセッションに移った孫プロセスがパイプを持つ場合があるため、出力は読み取らずに閉じる
    for pipe in (process.stdin, process.stdout, process.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()


def run_script(
    run: Sequence[str],
    *,
    cwd: Path,
    stdin: str = "",
    args: Sequence[str] = (),
    timeout_sec: float,
    limit_key: str = "timeouts.script_sec",
    env: Mapping[str, str | None] | None = None,
    label: Sequence[str] | None = None,
) -> ScriptResult:
    """コマンドを `cwd` で動かし、制限時間を超えたら止める。

    `limit_key` は時間切れの表示に使用する、`timeout_sec` の原因の設定のキー。
    `label` は例外の `run` とログに表示するコマンド。`None` なら `run`。
    """
    return _run(
        list(run),
        list(run if label is None else label),
        cwd=cwd,
        stdin=stdin,
        args=args,
        limit=(timeout_sec, limit_key),
        env=_child_env(env),
    )


def _child_env(env: Mapping[str, str | None] | None) -> dict[str, str] | None:
    """サーバーの環境変数に `env` を重ねた子プロセスの環境を返す（値が `None` のキーは除く）。"""
    # 重ねる値が無い: サーバーの環境をそのまま引き継ぐ
    if env is None:
        return None
    return child_process_env(env)


def _timeout_error(run: list[str], cwd: Path, seconds: float, key: str) -> ScriptTimeoutError:
    """制限時間で止めたことを警告のログに残し、時間切れの例外を作る（送らない）。"""
    text = limit_text(seconds, key)
    logger.warning("スクリプトを制限時間で止めた（コマンド: %s・cwd: %s・%s）", run, cwd, text)
    return ScriptTimeoutError(run, f"制限時間（{text}）を超えたため、スクリプトを止めました。")


def _run(
    resolved: list[str],
    run: list[str],
    *,
    cwd: Path,
    stdin: str,
    args: Sequence[str],
    limit: tuple[float, str],
    env: dict[str, str] | None,
) -> ScriptResult:
    """置き換えたコマンドを動かす。"""
    command = check_runnable(resolved, cwd=cwd)
    full = [*command, *args]
    # 応答の上限を持つ要求の中では、上限までの残りの時間に収める
    seconds, key = wait_limit(*limit)
    # 残りの時間が無い: 起動しない
    if seconds <= 0:
        raise _timeout_error(run, cwd, seconds, key)
    started = time.monotonic()
    process = subprocess.Popen(  # noqa: S603
        full,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(stdin.encode("utf-8"), timeout=seconds)
    except subprocess.TimeoutExpired as error:
        stop_process(process)
        raise _timeout_error(run, cwd, seconds, key) from error
    log_long_wait(" ".join(run), time.monotonic() - started, limit[1], limit[0])
    out_text = stdout.decode("utf-8", errors="replace")
    err_text = stderr.decode("utf-8", errors="replace")
    if process.returncode != 0:
        tail = "\n".join(err_text.strip().splitlines()[-STDERR_TAIL_LINES:])
        raise ScriptFailedError(
            list(run),
            f"終了コード {process.returncode} で終わりました。\n{tail}",
            exit_code=process.returncode,
            stdout=out_text,
            stderr=err_text,
        )
    return ScriptResult(stdout=out_text, stderr=err_text)
