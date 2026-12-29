from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.shared.child_process import (
    ScriptFailedError,
    ScriptNotFoundError,
    ScriptTimeoutError,
    check_runnable,
    run_script,
    stop_process,
)
from project_index.shared.deadline import (
    Deadline,
    RequestLimits,
    request_limits,
    start_deadline,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def test_run_script(tmp_path: Path) -> None:
    """標準入力を受けて標準出力を返す（正常系）。"""
    # 準備
    run = [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"]
    # 実行
    result = run_script(run, cwd=tmp_path, stdin="abc", timeout_sec=10)
    # 検証
    assert result.stdout == "ABC\n"


def test_run_script_when_cwd(tmp_path: Path) -> None:
    """配信元の直下で動かす（正常系）。"""
    # 準備
    run = [sys.executable, "-c", "import os; print(os.getcwd())"]
    # 実行
    result = run_script(run, cwd=tmp_path, timeout_sec=10)
    # 検証
    assert Path(result.stdout.strip()).resolve() == tmp_path.resolve()


def test_run_script_when_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """環境変数を重ねて動かす（正常系）。"""
    # 準備
    monkeypatch.setenv("A", "outer")
    monkeypatch.setenv("B", "outer")
    run = [
        sys.executable,
        "-c",
        "import os; print(os.environ.get('A', 'none'), os.environ.get('B', 'none'))",
    ]
    # 実行
    result = run_script(run, cwd=tmp_path, timeout_sec=10, env={"A": "inner", "B": None})
    # 検証
    assert result.stdout == "inner none\n"


def test_run_script_when_timeout(tmp_path: Path) -> None:
    """制限時間を超える（異常系）。"""
    # 準備
    code = (
        "import os, pathlib, time; pathlib.Path('pid').write_text(str(os.getpid())); time.sleep(10)"
    )
    run = [sys.executable, "-c", code]
    # 実行・検証
    with pytest.raises(ScriptTimeoutError, match=r"1 秒・設定のキー timeouts\.script_sec"):
        run_script(run, cwd=tmp_path, timeout_sec=1.0)
    pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_run_script_when_failed(tmp_path: Path) -> None:
    """終了コードが 0 以外（異常系）。"""
    # 準備
    code = (
        "import sys\nfor i in range(1, 11):\n    print(f'line{i}', file=sys.stderr)\nsys.exit(1)\n"
    )
    run = [sys.executable, "-c", code]
    # 実行・検証
    with pytest.raises(ScriptFailedError) as exc_info:
        run_script(run, cwd=tmp_path, timeout_sec=10)
    assert exc_info.value.exit_code == 1
    assert "line6" in exc_info.value.reason
    assert "line10" in exc_info.value.reason
    assert "line5" not in exc_info.value.reason


def test_run_script_when_label(tmp_path: Path) -> None:
    """失敗の例外は表示するコマンドを持つ（異常系）。"""
    # 準備
    run = [sys.executable, "-c", "import sys; sys.exit(1)"]
    # 実行・検証
    with pytest.raises(ScriptFailedError) as exc_info:
        run_script(run, cwd=tmp_path, timeout_sec=10, label=["python3", "scripts/fail.py"])
    assert exc_info.value.run == ["python3", "scripts/fail.py"]


def test_check_runnable(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """PATH のコマンドとあるスクリプト（正常系）。"""
    # 準備
    write_files(tmp_path, {"scripts/a.py": "print('a')\n"})
    # 実行
    result = check_runnable(["python3", "scripts/a.py"], cwd=tmp_path)
    # 検証
    assert Path(result[0]).is_absolute()
    assert Path(result[0]).name == "python3"


def test_check_runnable_when_server_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH に無いコマンドをサーバーの Python の環境から引く（正常系）。"""
    # 準備
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    bin_dir = tmp_path / "env" / "bin"
    bin_dir.mkdir(parents=True)
    command = bin_dir / "project-index"
    command.write_text("#!/bin/sh\n", encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(empty_dir))
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    # 実行
    result = check_runnable(["project-index", "prompt-doc"], cwd=tmp_path)
    # 検証
    assert result == [str(command), "prompt-doc"]


def test_check_runnable_when_symlink(tmp_path: Path) -> None:
    """仮想環境の Python のリンクをたどらない（正常系）。"""
    # 準備
    link = tmp_path / ".venv" / "bin" / "python"
    link.parent.mkdir(parents=True)
    link.symlink_to(sys.executable)
    # 実行
    absolute = check_runnable([str(link), "-m", "x"], cwd=tmp_path)
    relative = check_runnable([".venv/bin/python", "-m", "x"], cwd=tmp_path)
    # 検証
    assert absolute == [str(link), "-m", "x"]
    assert relative == [str(link), "-m", "x"]


def test_check_runnable_when_empty(tmp_path: Path) -> None:
    """コマンドが空（異常系）。"""
    # 実行・検証
    with pytest.raises(ScriptNotFoundError):
        check_runnable([], cwd=tmp_path)


def test_check_runnable_when_command_missing(tmp_path: Path) -> None:
    """コマンドが無い（異常系）。"""
    # 実行・検証
    with pytest.raises(ScriptNotFoundError):
        check_runnable(["no-such-command-xyz"], cwd=tmp_path)


def test_check_runnable_when_script_missing(tmp_path: Path) -> None:
    """スクリプトのファイルが無い（異常系）。"""
    # 実行・検証
    with pytest.raises(ScriptNotFoundError) as exc_info:
        check_runnable(["python3", "scripts/none.py"], cwd=tmp_path)
    assert "scripts/none.py" in exc_info.value.reason


def test_run_script_when_respond_by(tmp_path: Path) -> None:
    """応答の上限の前に止め、終了の処理を完了させる（異常系）。"""
    # 準備
    code = (
        "import pathlib, signal, sys, time\n"
        "def stop(*_):\n"
        "    time.sleep(1)\n"
        "    pathlib.Path('stopped').write_text('ok')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "time.sleep(10)\n"
    )
    started = time.monotonic()
    limits = RequestLimits(
        source_load=start_deadline("source_load_sec"),
        respond_by=Deadline(limit_sec=4, started=started, key="timeouts.docs_mcp_response_sec"),
    )
    # 実行・検証
    with (
        request_limits(limits),
        pytest.raises(ScriptTimeoutError, match=r"timeouts\.docs_mcp_response_sec"),
    ):
        run_script([sys.executable, "-c", code], cwd=tmp_path, timeout_sec=30)
    assert time.monotonic() - started < 4
    assert (tmp_path / "stopped").read_text(encoding="utf-8") == "ok"


def _start(code: str) -> subprocess.Popen[bytes]:
    """新しいセッションの Python の子プロセスを起動し、準備を知らせる 1 行を待つ。"""
    process = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True
    )
    assert process.stdout is not None
    process.stdout.readline()
    return process


def test_stop_process() -> None:
    """終了の要求で終了する（正常系）。"""
    # 準備
    process = _start("import time; print('ready', flush=True); time.sleep(5)")
    started = time.monotonic()
    # 実行
    stop_process(process)
    # 検証
    assert time.monotonic() - started < 1
    assert process.returncode == -signal.SIGTERM


def test_stop_process_when_term_ignored(set_timeouts: Callable[..., None]) -> None:
    """終了の要求を受け付けなければ強制終了する（正常系）。"""
    # 準備
    set_timeouts(process_stop_sec=1)
    process = _start(
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(10)"
    )
    started = time.monotonic()
    # 実行
    stop_process(process)
    # 検証
    assert time.monotonic() - started >= 1
    assert process.returncode == -signal.SIGKILL


def test_stop_process_when_not_killed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """強制終了に応答しない子プロセスを待ち続けない（正常系）。"""
    # 準備
    caplog.set_level(logging.WARNING, logger="project_index.shared.child_process")
    signals: list[int] = []

    def wait(timeout: float | None = None) -> int:
        raise subprocess.TimeoutExpired(["x"], timeout or 0)

    def killpg(_pid: int, number: int) -> None:
        signals.append(number)

    monkeypatch.setattr(os, "killpg", killpg)
    process = SimpleNamespace(pid=4321, wait=wait, stdin=None, stdout=None, stderr=None)
    # 実行
    stop_process(cast("subprocess.Popen[bytes]", process))
    # 検証
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert "4321" in caplog.text
    assert "timeouts.process_stop_sec" in caplog.text
