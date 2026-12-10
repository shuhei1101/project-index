from __future__ import annotations

import logging
import subprocess
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.lifecycle.control import RestartControl
from project_index.features.lifecycle.types import COMMAND_TIMEOUT_SEC
from project_index.features.lifecycle.update import _reinstall_mdmark, _run, update_clone
from project_index.shared.errors import RestartInProgressError, UpdateFailedError

if TYPE_CHECKING:
    from pathlib import Path

    import uvicorn


type Response = tuple[int, str, str] | BaseException


def _ok(stdout: str = "") -> Response:
    """終了コード 0 の応答を作る。"""
    return (0, stdout, "")


class FakeRun:
    """呼ばれたコマンドを記録し、決めた応答を順に返す `subprocess.run` の偽物。"""

    def __init__(self, *responses: Response) -> None:
        self.responses = list(responses)
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, object]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return subprocess.CompletedProcess(argv, response[0], response[1], response[2])


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """`pyproject.toml` の `version` が `0.3.0` のクローンを返す。"""
    root = tmp_path / "clone"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "project-index"\nversion = "0.3.0"\n', encoding="utf-8"
    )
    return root


@pytest.fixture
def control() -> RestartControl:
    """uvicorn のサーバーのスタブを取り付けた再起動の制御を返す。"""
    result = RestartControl()
    result.attach(cast("uvicorn.Server", SimpleNamespace(should_exit=False)))
    return result


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeRun) -> None:
    """更新が呼ぶ `subprocess.run` を偽物に差し替える。"""
    monkeypatch.setattr("project_index.features.lifecycle.update.subprocess.run", fake)


def _install_mdmark(monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    """`PATH` の mdmark の CLI を探す `shutil.which` を、`path` を返す偽物に差し替える。"""

    def which(name: str) -> str | None:
        return path

    monkeypatch.setattr("project_index.features.lifecycle.update.shutil.which", which)


def test_update_clone(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """取り込んで移し替えが要らなければ再起動を要求する（正常系）。"""
    # 準備
    fake = FakeRun(_ok("aaa\n"), _ok(), _ok("bbb\n"), _ok(), _ok(""), _ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.version == "0.3.0"
    assert result.updated is True
    assert result.migration_needed is False
    assert result.restarting is True
    assert control.requested is True
    assert fake.calls[:4] == [
        ["git", "rev-parse", "HEAD"],
        ["git", "pull", "--ff-only"],
        ["git", "rev-parse", "HEAD"],
        ["uv", "sync"],
    ]
    assert fake.calls[4][0] == str(clone / ".venv" / "bin" / "python")
    assert fake.calls[4][1:] == ["-m", "project_index", "migrate", "--plan"]
    assert fake.calls[5] == ["npm", "install", "-g", "github:shuhei1101/mdmark#develop"]
    assert {call["cwd"] for call in fake.kwargs[:5]} == {clone}
    assert result.mdmark is not None
    assert result.mdmark.reinstalled is True


def test_update_clone_when_up_to_date(monkeypatch: pytest.MonkeyPatch, clone: Path) -> None:
    """新しい commit が無ければ mdmark の CLI だけを入れ直す（正常系）。"""
    # 準備
    control = RestartControl(running_commit="aaa")
    control.attach(cast("uvicorn.Server", SimpleNamespace(should_exit=False)))
    fake = FakeRun(_ok("aaa\n"), _ok(), _ok("aaa\n"), _ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.updated is False
    assert result.restarting is False
    assert result.version == result.previous_version
    assert ["uv", "sync"] not in fake.calls
    assert fake.calls.count(["npm", "install", "-g", "github:shuhei1101/mdmark#develop"]) == 1
    assert result.mdmark is not None
    assert result.mdmark.reinstalled is True
    assert control.requested is False


def test_update_clone_when_running_process_stale(
    monkeypatch: pytest.MonkeyPatch, clone: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """取り込む commit が無くても、起動した commit と違えば起動し直す（正常系）。"""
    # 準備
    control = RestartControl(running_commit="a")
    control.attach(cast("uvicorn.Server", SimpleNamespace(should_exit=False)))
    fake = FakeRun(_ok("b\n"), _ok(), _ok("b\n"), _ok(), _ok(""), _ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    caplog.set_level(logging.INFO, logger="project_index.features.lifecycle.update")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.updated is False
    assert result.restarting is True
    assert result.previous_commit == "a"
    assert result.commit == "b"
    assert result.version == "0.3.0"
    assert control.requested is True
    assert ["uv", "sync"] in fake.calls
    assert fake.calls[4][1:] == ["-m", "project_index", "migrate", "--plan"]
    assert any(
        "a" in record.getMessage() and "b" in record.getMessage() and record.levelno == logging.INFO
        for record in caplog.records
        if "起動し直す" in record.getMessage()
    )


def test_update_clone_when_running_commit_unknown(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """起動した commit が無ければ取り込んだかだけで決める（正常系）。"""
    # 準備
    fake = FakeRun(_ok("aaa\n"), _ok(), _ok("aaa\n"), _ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.updated is False
    assert result.restarting is False
    assert result.previous_commit is None
    assert ["uv", "sync"] not in fake.calls


def test_update_clone_when_migration_needed(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """移し替えが要れば再起動しない（正常系）。"""
    # 準備
    fake = FakeRun(_ok("aaa\n"), _ok(), _ok("bbb\n"), _ok(), _ok("2: rename a to b\n"), _ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.migration_needed is True
    assert result.restarting is False
    assert control.requested is False
    assert fake.calls.count(["npm", "install", "-g", "github:shuhei1101/mdmark#develop"]) == 1


def test_update_clone_when_in_progress(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """再起動を要求済みなら断る（異常系）。"""
    # 準備
    fake = FakeRun()
    _install(monkeypatch, fake)
    control.request()
    # 実行・検証
    with pytest.raises(RestartInProgressError):
        update_clone(clone, control=control, mdmark_ref="develop")
    assert fake.calls == []


def test_update_clone_when_up_to_date_then_again(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """新しい commit が無くて返した後にもう一度呼べる（正常系）。"""
    # 準備
    fake = FakeRun(_ok("aaa\n"), _ok(), _ok("aaa\n"), _ok("aaa\n"), _ok(), _ok("aaa\n"))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, None)
    update_clone(clone, control=control, mdmark_ref="develop")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.updated is False


def test_update_clone_when_failed_then_again(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """取り込みに失敗した後にもう一度呼べる（異常系）。"""
    # 準備
    fake = FakeRun(
        _ok("aaa\n"),
        (1, "", "Not possible to fast-forward"),
        _ok("aaa\n"),
        _ok(),
        _ok("aaa\n"),
    )
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, None)
    with pytest.raises(UpdateFailedError):
        update_clone(clone, control=control, mdmark_ref="develop")
    # 実行
    result = update_clone(clone, control=control, mdmark_ref="develop")
    # 検証
    assert result.updated is False


def test_update_clone_when_pull_fails(
    monkeypatch: pytest.MonkeyPatch, clone: Path, control: RestartControl
) -> None:
    """取り込みに失敗したら mdmark を入れ直さない（異常系）。"""
    # 準備
    fake = FakeRun(_ok("aaa\n"), (1, "", "Not possible to fast-forward"))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行・検証
    with pytest.raises(UpdateFailedError, match="git pull --ff-only"):
        update_clone(clone, control=control, mdmark_ref="develop")
    assert fake.calls == [["git", "rev-parse", "HEAD"], ["git", "pull", "--ff-only"]]


def test_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """標準出力を返す（正常系）。"""
    # 準備
    fake = FakeRun(_ok("abc"))
    _install(monkeypatch, fake)
    # 実行
    result = _run(["git", "status"], cwd=tmp_path)
    # 検証
    assert result == "abc"
    assert fake.kwargs[0]["timeout"] == COMMAND_TIMEOUT_SEC


def test_run_when_failed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """終了コードが 0 以外（異常系）。"""
    # 準備
    fake = FakeRun((1, "", "Not possible to fast-forward"))
    _install(monkeypatch, fake)
    # 実行・検証
    with pytest.raises(UpdateFailedError) as exc_info:
        _run(["git", "pull", "--ff-only"], cwd=tmp_path)
    assert exc_info.value.command == ["git", "pull", "--ff-only"]
    assert exc_info.value.stderr == "Not possible to fast-forward"


def test_run_when_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """打ち切る（異常系）。"""
    # 準備
    fake = FakeRun(subprocess.TimeoutExpired(["uv", "sync"], COMMAND_TIMEOUT_SEC))
    _install(monkeypatch, fake)
    # 実行・検証
    with pytest.raises(UpdateFailedError):
        _run(["uv", "sync"], cwd=tmp_path)


def test_run_when_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """コマンドが無い（異常系）。"""
    # 準備
    fake = FakeRun(FileNotFoundError("uv"))
    _install(monkeypatch, fake)
    # 実行・検証
    with pytest.raises(UpdateFailedError):
        _run(["uv", "sync"], cwd=tmp_path)


def test_reinstall_mdmark(monkeypatch: pytest.MonkeyPatch) -> None:
    """参照を付けて入れ直す（正常系）。"""
    # 準備
    fake = FakeRun(_ok())
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = _reinstall_mdmark("v0.13.0")
    # 検証
    assert result is not None
    assert result.ref == "v0.13.0"
    assert result.reinstalled is True
    assert result.error is None
    assert fake.calls == [["npm", "install", "-g", "github:shuhei1101/mdmark#v0.13.0"]]
    assert fake.kwargs[0]["timeout"] == COMMAND_TIMEOUT_SEC


def test_reinstall_mdmark_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """mdmark の CLI が無ければ入れ直さない（正常系）。"""
    # 準備
    fake = FakeRun()
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, None)
    # 実行
    result = _reinstall_mdmark("develop")
    # 検証
    assert result is None
    assert fake.calls == []


def test_reinstall_mdmark_when_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """npm が失敗しても例外にせず理由を返す（正常系）。"""
    # 準備
    fake = FakeRun((1, "", "npm error code ENOTFOUND"))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = _reinstall_mdmark("develop")
    # 検証
    assert result is not None
    assert result.reinstalled is False
    assert result.error is not None
    assert "npm install -g github:shuhei1101/mdmark#develop: 終了コード 1" in result.error
    assert "npm error code ENOTFOUND" in result.error


def test_reinstall_mdmark_when_npm_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """npm が無い（正常系）。"""
    # 準備
    fake = FakeRun(FileNotFoundError("npm"))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = _reinstall_mdmark("develop")
    # 検証
    assert result is not None
    assert result.reinstalled is False
    assert (
        result.error == "npm install -g github:shuhei1101/mdmark#develop: コマンドが見つかりません"
    )


def test_reinstall_mdmark_when_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """打ち切る（正常系）。"""
    # 準備
    fake = FakeRun(subprocess.TimeoutExpired(["npm"], COMMAND_TIMEOUT_SEC))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = _reinstall_mdmark("develop")
    # 検証
    assert result is not None
    assert result.reinstalled is False
    assert result.error is not None
    assert "300 秒で打ち切りました" in result.error


def test_reinstall_mdmark_when_os_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """npm を実行できない（正常系）。"""
    # 準備
    fake = FakeRun(PermissionError("Permission denied"))
    _install(monkeypatch, fake)
    _install_mdmark(monkeypatch, "/usr/local/bin/mdmark")
    # 実行
    result = _reinstall_mdmark("develop")
    # 検証
    assert result is not None
    assert result.reinstalled is False
    assert result.error == "npm install -g github:shuhei1101/mdmark#develop: Permission denied"
