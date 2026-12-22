from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import sys
import threading
import time
from contextlib import closing, contextmanager
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING, cast

import pytest
import uvicorn

from project_index import main as main_module
from project_index.features.access.types import Target
from project_index.features.documents.parse_upkeep import ParseUpkeep
from project_index.main import (
    PortInUseError,
    build_handlers,
    check_port,
    run_serve,
)
from project_index.shared.errors import SourceNotServedError
from project_index.shared.settings import load_settings
from tests.conftest import load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.store import DocumentStore
    from project_index.features.settings.types import SourceEntry, TerminalConfig
    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers
    from project_index.shared.settings import Settings


@pytest.fixture(autouse=True)
def _join_background_threads() -> Generator[None]:
    """各テストの後に、`project-index-` で始まる名前の生きているスレッドが無くなるまで join する。

    裏のスレッドが起動する子プロセスが、fork から exec までの間に後のテストのソケットの fd を持ち続けないようにする。
    """
    yield
    while alive := [
        thread for thread in threading.enumerate() if thread.name.startswith("project-index-")
    ]:
        for thread in alive:
            thread.join(timeout=30)
        stuck = [thread.name for thread in alive if thread.is_alive()]
        if stuck:
            pytest.fail(f"30 秒を過ぎても終わらないスレッドがあります: {stuck}")


def _free_port() -> int:
    """OS が払い出して閉じたポートの番号を返す。"""
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _listening() -> Generator[int]:
    """テストが `listen` しているポートの番号を渡す。"""
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield int(sock.getsockname()[1])


@pytest.fixture
def serve_settings(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """配信できる配信元 1 つの端末の設定を `PROJECT_INDEX_CONFIG` に入れ、その場所を返す。"""
    write_files(tmp_path / "ws", sample_files)
    settings = tmp_path / "settings.yaml"
    settings.write_text(
        f'version: "1"\nclone: {tmp_path}\nstate_dir: {tmp_path / "state"}\n'
        f"sources:\n  - config: {tmp_path / 'ws' / 'project-index.yaml'}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(settings))
    return settings


def test_run_serve(
    serve_settings: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """待ち受けて配信元を出す（正常系）。"""
    # 準備
    port = _free_port()
    monkeypatch.setenv("PROJECT_INDEX_PORT", str(port))
    configs: list[dict[str, object]] = []
    real_config = uvicorn.Config

    def recording_config(*args: object, **kwargs: object) -> uvicorn.Config:
        configs.append(kwargs)
        return cast("Callable[..., uvicorn.Config]", real_config)(*args, **kwargs)

    def fake_run(self: uvicorn.Server, *args: object, **kwargs: object) -> None:
        self.started = True

    threads: list[threading.Thread] = []
    real_start_loading = main_module.start_loading

    def recording_start_loading(handlers: Handlers) -> threading.Thread:
        thread = real_start_loading(handlers)
        threads.append(thread)
        return thread

    exited: list[int] = []

    def fake_exit(code: int) -> None:
        exited.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(uvicorn, "Config", recording_config)
    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(main_module, "start_loading", recording_start_loading)
    monkeypatch.setattr(os, "_exit", fake_exit)
    # 実行
    with pytest.raises(SystemExit):
        run_serve(argparse.Namespace())
    threads[0].join(timeout=30)
    # 検証
    lines = capsys.readouterr().out.splitlines()
    assert exited == [0]
    assert lines.index(f"http://127.0.0.1:{port}/") < lines.index("sample")
    assert configs[0]["host"] == "127.0.0.1"


def test_run_serve_when_config_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """端末の設定が違反する（異常系）。"""
    # 準備
    settings = tmp_path / "settings.yaml"
    settings.write_text(
        'version: "1"\nclone: /tmp/clone\nport: abc\nsources:\n  - id: a\n', encoding="utf-8"
    )
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(settings))
    # 実行
    code = run_serve(argparse.Namespace())
    # 検証
    error = capsys.readouterr().err
    assert code == 2
    assert "sources[0].config" in error
    assert "port" in error


def test_run_serve_when_port_in_use(
    serve_settings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ポートが使用中（異常系）。"""
    # 準備・実行
    with _listening() as port:
        monkeypatch.setenv("PROJECT_INDEX_PORT", str(port))
        code = run_serve(argparse.Namespace())
    # 検証
    error = capsys.readouterr().err
    assert code == 3
    assert str(port) in error
    assert "PROJECT_INDEX_PORT" in error


def test_run_serve_when_prompt_invalid(
    tmp_path: Path,
    serve_settings: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """プロンプトの YAML が違反する（異常系）。"""
    from project_index.features.prompt_doc.runtime import DEFAULT_PROMPTS_DIR

    # 準備
    prompts = tmp_path / "prompts"
    shutil.copytree(DEFAULT_PROMPTS_DIR, prompts)
    broken = prompts / "mcp/project-index/tools/search-docs.yaml"
    value = load_yaml(broken.read_text(encoding="utf-8"))
    del value["kind"]
    broken.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PROJECT_INDEX_PROMPTS_DIR", str(prompts))
    monkeypatch.setenv("PROJECT_INDEX_PORT", str(_free_port()))
    runs: list[uvicorn.Server] = []

    def fake_run(self: uvicorn.Server, *args: object, **kwargs: object) -> None:
        runs.append(self)

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    # 実行
    code = run_serve(argparse.Namespace())
    # 検証
    error = capsys.readouterr().err
    assert code == 4
    assert str(broken) in error
    assert "kind" in error
    assert runs == []


def test_run_serve_when_restart(serve_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """再起動の要求で同じプロセスを置き換える（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", str(_free_port()))
    captured: dict[str, object] = {}
    real_build_handlers = main_module.build_handlers

    def spy_build_handlers(terminal: TerminalConfig, settings: Settings) -> Handlers:
        handlers = real_build_handlers(terminal, settings)
        captured["handlers"] = handlers
        return handlers

    configs: list[dict[str, object]] = []
    real_config = uvicorn.Config

    def recording_config(*args: object, **kwargs: object) -> uvicorn.Config:
        configs.append(kwargs)
        return cast("Callable[..., uvicorn.Config]", real_config)(*args, **kwargs)

    def fake_run(self: uvicorn.Server, *args: object, **kwargs: object) -> None:
        self.started = True
        cast("Handlers", captured["handlers"]).restart.request()

    executed: list[tuple[str, list[str]]] = []

    def fake_execv(path: str, argv: list[str]) -> None:
        executed.append((path, argv))

    monkeypatch.setattr(main_module, "build_handlers", spy_build_handlers)
    monkeypatch.setattr(uvicorn, "Config", recording_config)
    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(os, "execv", fake_execv)
    # 実行
    run_serve(argparse.Namespace())
    # 検証
    assert executed == [(sys.executable, [sys.executable, "-m", "project_index", "serve"])]
    assert configs[0]["timeout_graceful_shutdown"] == 30 * 1.5


def test_run_serve_when_stopped(serve_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """再起動の要求が無い停止は os._exit で終える（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", str(_free_port()))

    def fake_run(self: uvicorn.Server, *args: object, **kwargs: object) -> None:
        self.started = True

    exited: list[int] = []
    executed: list[tuple[str, list[str]]] = []

    def fake_exit(code: int) -> None:
        exited.append(code)
        raise SystemExit(code)

    def fake_execv(path: str, argv: list[str]) -> None:
        executed.append((path, argv))

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(os, "_exit", fake_exit)
    monkeypatch.setattr(os, "execv", fake_execv)
    # 実行
    with pytest.raises(SystemExit):
        run_serve(argparse.Namespace())
    # 検証
    assert exited == [0]
    assert executed == []


def test_run_serve_when_log_after_close(
    serve_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """閉じた後に裏のスレッドがログを出してもログのファイルを開き直さない（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", str(_free_port()))
    captured: dict[str, object] = {}
    real_build_handlers = main_module.build_handlers
    # 裏のスレッドの記録がフィルターに入った合図と、その記録を先へ進める合図
    entered = threading.Event()
    released = threading.Event()

    def spy_build_handlers(terminal: TerminalConfig, settings: Settings) -> Handlers:
        handlers = real_build_handlers(terminal, settings)
        captured["handlers"] = handlers
        return handlers

    def hold_late_record(record: logging.LogRecord) -> bool:
        # 裏のスレッドの記録だけを、ハンドラーを閉じた後まで止める
        if threading.current_thread().name == "project-index-late-log":
            entered.set()
            released.wait(timeout=30)
        return True

    def fake_run(self: uvicorn.Server, *args: object, **kwargs: object) -> None:
        file_handlers = [
            handler
            for handler in logging.getLogger().handlers
            if isinstance(handler, RotatingFileHandler)
        ]
        captured["file_handler"] = file_handlers[0]
        file_handlers[0].addFilter(hold_late_record)
        captured["thread"] = threading.Thread(
            target=logging.getLogger("project_index.tests").warning,
            args=("閉じた後のログ",),
            name="project-index-late-log",
        )
        captured["thread"].start()
        entered.wait(timeout=30)
        self.started = True
        cast("Handlers", captured["handlers"]).restart.request()

    executed: list[tuple[str, list[str]]] = []

    def fake_execv(path: str, argv: list[str]) -> None:
        executed.append((path, argv))

    monkeypatch.setattr(main_module, "build_handlers", spy_build_handlers)
    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(os, "execv", fake_execv)
    # 実行
    run_serve(argparse.Namespace())
    released.set()
    cast("threading.Thread", captured["thread"]).join(timeout=30)
    # 検証
    assert len(executed) == 1
    assert cast("RotatingFileHandler", captured["file_handler"]).stream is None
    log_file = serve_settings.parent / "state" / "logs" / "project-index.log"
    assert "閉じた後のログ" not in log_file.read_text(encoding="utf-8")


def test_check_port() -> None:
    """空いているポート（正常系）。"""
    # 準備
    port = _free_port()
    # 実行・検証
    check_port("127.0.0.1", port)


def test_check_port_when_time_wait() -> None:
    """閉じたばかりの接続が残るポート（正常系）。"""
    # 準備
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = int(server.getsockname()[1])
        with closing(socket.create_connection(("127.0.0.1", port))):
            connection, _ = server.accept()
            # サーバー側から先に閉じて、サーバー側のポートに TIME_WAIT を残す
            connection.close()
    # 実行・検証
    check_port("127.0.0.1", port)


def test_check_port_when_in_use() -> None:
    """使用中のポート（異常系）。"""
    # 準備・実行・検証
    with _listening() as port, pytest.raises(PortInUseError) as exc_info:
        check_port("127.0.0.1", port)
    assert exc_info.value.port == port


def test_build_handlers(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """部品を作り配信元は読まない（正常系）。"""
    # 準備
    write_files(tmp_path / "ok", sample_files)
    write_files(
        tmp_path / "broken",
        {
            "project-index.yaml": (
                "name: broken\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"
            )
        },
    )
    state_dir = tmp_path / "new-state"
    terminal = make_terminal_config(
        state_dir=state_dir,
        sources=[
            make_entry(str(tmp_path / "ok" / "project-index.yaml")),
            make_entry(str(tmp_path / "broken" / "project-index.yaml")),
        ],
    )
    # 実行
    handlers = build_handlers(terminal, load_settings())
    loading = handlers.registry.loading
    statuses_before = handlers.registry.statuses()
    handlers.reload_sources(terminal)
    # 検証
    assert state_dir.is_dir()
    assert loading is True
    assert statuses_before == []
    assert len(handlers.registry.served()) == 1
    assert len(handlers.registry.statuses()) == 2
    assert "session-context" not in handlers.prompts.prompts
    assert "mcp/project-index/instructions" in handlers.prompts.prompts
    assert handlers.snapshots.keep == 20
    assert handlers.snapshots.retention_days == 7
    assert handlers.snapshots.max_bytes == 10 * 1024**3
    assert handlers.store.caches.budget.limit_bytes == 2 * 1024**3
    assert handlers.snapshots.gate is handlers.gate
    assert handlers.store.gate is handlers.gate
    assert handlers.checks.gate is handlers.gate


def test_build_handlers_when_parse_store_unavailable(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """保存先を開けなくても部品を作る（正常系）。"""
    # 準備
    write_files(tmp_path / "ok", sample_files)
    state_dir = tmp_path / "state"
    (state_dir / "parse-store.sqlite3").mkdir(parents=True)
    terminal = make_terminal_config(
        state_dir=state_dir, sources=[make_entry(str(tmp_path / "ok" / "project-index.yaml"))]
    )
    # 実行
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    # 検証
    assert len(handlers.registry.served()) == 1
    assert "解析結果を保存できない" in caplog.text


def test_build_handlers_when_prompt_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """プロンプトの YAML が違反すると部品を作らない（異常系）。"""
    from project_index.features.prompt_doc.types import PromptInvalidError

    # 準備
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    monkeypatch.setenv("PROJECT_INDEX_PROMPTS_DIR", str(prompts))
    state_dir = tmp_path / "new-state"
    terminal = make_terminal_config(state_dir=state_dir)
    # 実行
    with pytest.raises(PromptInvalidError):
        build_handlers(terminal, load_settings())
    # 検証
    assert not state_dir.exists()


SYNC_SCHEMA = "title: rule\ntype: object\nproperties:\n  id: {type: string}\nrequired: [id]\n"


SYNC_RULES_CONFIG = (
    "name: {name}\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    metadata:\n"
    "      name: title\n"
)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """記録した警告のログの本文を返す。"""
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def test_build_handlers_when_out_of_sync(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """初回の読み込みでもずれを警告のログに書く（正常系）。"""
    # 準備
    write_files(
        tmp_path / "ws",
        {
            "project-index.yaml": SYNC_RULES_CONFIG.format(name="sample"),
            "schemas/rule.schema.yaml": SYNC_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\ntitle: 文書 1\n",
            "docs/rule/doc-2.yaml": "id: doc-2\n",
        },
    )
    terminal = make_terminal_config(
        sources=[make_entry(str(tmp_path / "ws" / "project-index.yaml"))]
    )
    # 実行
    handlers = build_handlers(terminal, load_settings())
    with caplog.at_level(logging.WARNING):
        handlers.reload_sources(terminal)
        _wait_until(lambda: not handlers.checks.checking)
    # 検証
    warnings = [message for message in _warnings(caplog) if "sample" in message]
    assert len(warnings) == 1
    assert "name（title）" in warnings[0]
    assert len(handlers.registry.served()) == 1


def test_build_handlers_when_default_ref_moved(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """default_ref が進んだ後は新しい設定で文書を読む（正常系）。"""
    # 準備
    config = (
        "name: a\n"
        "documents:\n"
        "  - id: rules\n"
        "    paths: [docs/rule/*.yaml]\n"
        "    schema: schemas/rule.schema.yaml\n"
    )
    root = git_repo(
        {
            "project-index.yaml": config,
            "schemas/rule.schema.yaml": SYNC_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\ntitle: タイトル\n",
        }
    )
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    before = handlers.registry.get("a")
    handlers.store.load(Target(before, before.root, None, None, "read"))
    commit_all(root, {"project-index.yaml": config + "    metadata:\n      name: title\n"})
    # 実行
    source = handlers.registry.get("a")
    documents = handlers.store.load(Target(source, source.root, None, None, "read")).documents
    # 検証
    assert [document.metadata["name"] for document in documents] == ["タイトル"]


def _wait_until(predicate: Callable[[], bool], timeout: float = 30) -> None:
    """`predicate` が真になるまで待つ（`timeout` 秒を超えたら AssertionError）。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "待ち時間の上限を超えた"
        time.sleep(0.05)


def _recording_budget_start(handlers: Handlers) -> list[bool]:
    """キャッシュの上限の補正の開始を、スレッドを起こさない記録に差し替える（検査を始める前かを記録する）。"""
    starts: list[bool] = []

    def start() -> threading.Thread:
        checks = handlers.checks
        starts.append(not checks.checking and checks.get("sample") is None)
        return threading.Thread()

    handlers.store.caches.budget.start = start
    return starts


@pytest.fixture(autouse=True)
def upkeep_starts(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """解析結果の保存先の手入れの開始を、スレッドを起こさない記録に差し替える（検査中かの関数の結果を記録する）。"""
    starts: list[bool] = []

    def start(_self: ParseUpkeep, busy: Callable[[], bool]) -> threading.Thread:
        starts.append(busy())
        return threading.Thread()

    monkeypatch.setattr(ParseUpkeep, "start", start)
    return starts


def test_start_loading(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    capsys: pytest.CaptureFixture[str],
    upkeep_starts: list[bool],
) -> None:
    """裏で配信元を読み ID を出す（正常系）。"""
    # 準備
    write_files(tmp_path / "ws", sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(tmp_path / "ws" / "project-index.yaml"))]
    )
    handlers = build_handlers(terminal, load_settings())
    starts = _recording_budget_start(handlers)
    # 実行
    thread = main_module.start_loading(handlers)
    thread.join(timeout=30)
    _wait_until(lambda: not handlers.checks.checking and not handlers.snapshots.exporting)
    # 検証
    assert handlers.registry.loading is False
    assert len(handlers.registry.served()) == 1
    assert handlers.checks.get("sample") is not None
    assert "sample" in capsys.readouterr().out.splitlines()
    # 補正は、検査を始める前に 1 回始まる
    assert starts == [True]
    # 保存先の手入れも 1 回始まる
    assert len(upkeep_starts) == 1


def test_start_loading_when_failed(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """検査の例外をログに書いて待ちを解く（異常系）。"""
    # 準備
    write_files(tmp_path / "ws", sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(tmp_path / "ws" / "project-index.yaml"))]
    )
    handlers = build_handlers(terminal, load_settings())

    def failing_refresh(store: DocumentStore, source: ServedSource) -> SourceCheck:
        msg = "検査に失敗した"
        raise RuntimeError(msg)

    handlers.checks.refresh = failing_refresh
    starts = _recording_budget_start(handlers)
    # 実行
    with caplog.at_level(logging.ERROR):
        thread = main_module.start_loading(handlers)
        thread.join(timeout=30)
        _wait_until(lambda: not handlers.checks.checking)
    # 検証
    assert len([record for record in caplog.records if record.levelno == logging.ERROR]) == 1
    assert handlers.registry.loading is False
    assert starts == [True]


def test_start_loading_when_load_failed(
    make_terminal_config: Callable[..., TerminalConfig],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """読み込みの例外をログに書き、補正を始めて検査は始めない（異常系）。"""
    # 準備
    handlers = build_handlers(make_terminal_config(sources=[]), load_settings())

    def failing_load(terminal: TerminalConfig) -> None:
        msg = "読み込みに失敗した"
        raise RuntimeError(msg)

    checked: list[bool] = []

    def record_check(*_args: object, **_kwargs: object) -> None:
        checked.append(True)

    monkeypatch.setattr(handlers.registry, "load", failing_load)
    monkeypatch.setattr(main_module, "check_and_export_later", record_check)
    starts = _recording_budget_start(handlers)
    # 実行
    with caplog.at_level(logging.ERROR):
        thread = main_module.start_loading(handlers)
        thread.join(timeout=30)
    # 検証
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "配信元の読み込みに失敗した"
    ]
    assert starts == [True]
    assert checked == []


def test_build_handlers_when_unknown_key_reloaded(
    make_terminal_config: Callable[..., TerminalConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """再読み込みで知らないキーを差し替える（正常系）。"""
    # 準備
    terminal = make_terminal_config()
    handlers = build_handlers(terminal, load_settings())
    new_terminal = make_terminal_config(unknown_keys=["mindstella"])
    caplog.set_level(logging.WARNING)
    # 実行
    handlers.reload_sources(new_terminal)
    # 検証
    assert handlers.terminal.unknown_keys == ["mindstella"]
    assert any("mindstella" in record.getMessage() for record in caplog.records)


def test_build_handlers_when_unknown_key_reloaded_changed(
    make_terminal_config: Callable[..., TerminalConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """変わった配信元の再読み込みでも知らないキーを差し替える（正常系）。"""
    # 準備
    terminal = make_terminal_config(unknown_keys=["old"])
    handlers = build_handlers(terminal, load_settings())
    new_terminal = make_terminal_config(unknown_keys=["mindstella"])
    caplog.set_level(logging.WARNING)
    # 実行
    handlers.reload_changed(new_terminal)
    # 検証
    assert handlers.terminal.unknown_keys == ["mindstella"]
    assert any("mindstella" in record.getMessage() for record in caplog.records)


@pytest.fixture
def two_worktrees(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    make_terminal_config: Callable[..., TerminalConfig],
) -> tuple[Handlers, dict[str, Target], TerminalConfig]:
    """Git の配信元 a・b のワークツリーを 1 つずつ読み込んだ配線済みの関数と、その読む場所・端末の設定を返す。"""
    roots = {name: git_repo(sample_files, name=name) for name in ("a", "b")}
    terminal = make_terminal_config(
        sources=[
            make_entry(str(root / "project-index.yaml"), source_id=name)
            for name, root in roots.items()
        ]
    )
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    targets: dict[str, Target] = {}
    for name, root in roots.items():
        worktree = root / ".claude" / "worktrees" / "x"
        run_git(root, "worktree", "add", "-b", "feat/x", str(worktree))
        targets[name] = Target(handlers.registry.get(name), worktree, None, worktree, "read")
        handlers.store.load(targets[name])
    return handlers, targets, terminal


def test_build_handlers_when_other_source_rebuilt(
    two_worktrees: tuple[Handlers, dict[str, Target], TerminalConfig],
    commit_all: Callable[..., str],
) -> None:
    """ほかの配信元の default_ref が進んでも、読み込み済みのワークツリーを残す（正常系）。"""
    # 準備
    handlers, targets, _ = two_worktrees
    commit_all(targets["b"].source.root, {"docs/rule/doc-1.yaml": "id: doc-1\nname: 更新後\n"})
    # 実行
    handlers.registry.get("b")
    # 検証
    assert handlers.store.has_worktree(targets["a"]) is True
    assert handlers.store.has_worktree(targets["b"]) is False


def test_build_handlers_when_excluded_source_deleted(
    two_worktrees: tuple[Handlers, dict[str, Target], TerminalConfig],
    commit_all: Callable[..., str],
) -> None:
    """default_ref の更新で除外された配信元の分も、次の再読み込みで捨てる（正常系）。"""
    # 準備
    handlers, targets, terminal = two_worktrees
    commit_all(targets["b"].source.root, {"project-index.yaml": "documents: 1\n"})
    with pytest.raises(SourceNotServedError):
        handlers.registry.get("b")
    without_b = terminal.model_copy(
        update={"sources": [entry for entry in terminal.sources if entry.id != "b"]}
    )
    # 実行
    handlers.reload_changed(without_b)
    # 検証
    assert handlers.store.has_worktree(targets["a"]) is True
    assert handlers.store.has_worktree(targets["b"]) is False
