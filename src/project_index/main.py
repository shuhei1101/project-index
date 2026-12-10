"""`project-index serve` の処理と部品の配線。"""

from __future__ import annotations

import errno
import logging
import os
import socket
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.describe.source_checks import SourceChecks
from project_index.features.lifecycle.control import RestartControl
from project_index.features.lifecycle.types import SERVE_ARGV, SHUTDOWN_WAIT_FACTOR
from project_index.features.post_write.notified import NotifiedStore
from project_index.features.post_write.types import NOTICE_PROMPT_ID
from project_index.features.prompt_doc.runtime import PromptSet, load_prompts, prompts_dir
from project_index.features.prompt_doc.types import PromptInvalidError
from project_index.features.settings.query import load_terminal_config, log_unknown_keys
from project_index.features.settings.types import TerminalConfig, TerminalConfigInvalidError
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import ServedSource, SourceStatus
from project_index.server.mcp.prompt_ids import mcp_prompt_ids
from project_index.shared.background import BackgroundGate
from project_index.shared.runtime import ExecutionSlots
from project_index.shared.settings import Settings, SettingsEnvInvalidError, load_settings
from project_index.shared.version import read_head
from project_index.shared.yaml_io import c_loader_available

if TYPE_CHECKING:
    import argparse

    # 部品は build_handlers の中で import するため、Handlers の型の注釈だけで参照する
    from project_index.features.convert.service import ConvertService  # noqa: TC004
    from project_index.features.documents.store import DocumentStore  # noqa: TC004
    from project_index.features.history.snapshot import SnapshotStore  # noqa: TC004
    from project_index.features.seen.store import SeenStore  # noqa: TC004
    from project_index.features.validation.service import DocumentChecker  # noqa: TC004
    from project_index.features.write.locks import (  # noqa: TC004
        RepositoryLocks,
        SourceLocks,
        WriteGates,
    )


from project_index.reload import (
    check_and_export_later,
    discard_source_caches,
    log_source_check,
    reload_changed_sources,
    reload_sources,
)
from project_index.serve_logging import close_logging, setup_logging

logger = logging.getLogger(__name__)
EXIT_CONFIG_INVALID = 2
EXIT_PORT_IN_USE = 3
EXIT_PROMPT_INVALID = 4
BIND_ERRORS = (errno.EADDRINUSE, errno.EACCES)


class PortInUseError(OSError):
    """待ち受けのアドレスとポートで待ち受けられないことを表す。"""

    def __init__(self, bind: str, port: int) -> None:
        super().__init__(f"{bind}:{port} は使用中です")
        self.bind = bind
        self.port = port


@dataclass(frozen=True)
class Handlers:
    """入口（読み取り API・MCP）が使う部品を 1 回だけ作ってまとめたもの。"""

    terminal: TerminalConfig
    # 起動時に 1 回だけ作った Settings（環境変数の値）
    settings: Settings
    registry: SourceRegistry
    store: DocumentStore
    snapshots: SnapshotStore
    converter: ConvertService
    seen: SeenStore
    locks: SourceLocks
    # 直コミットをリポジトリごとに 1 つずつにする（書き込み）
    repo_locks: RepositoryLocks
    settings_lock: threading.Lock
    checker: DocumentChecker
    reload_sources: Callable[[TerminalConfig], list[SourceStatus]]
    restart: RestartControl
    prompts: PromptSet
    checks: SourceChecks
    # 配信元の 1 行の追加・変更・削除の後に、変わった行の配信元だけを再読み込みする
    reload_changed: Callable[[TerminalConfig], list[SourceStatus]]
    # 読み取り API・文書の MCP の要求の応答中を数え、裏の検査と書き出しを休ませる関所
    gate: BackgroundGate
    # 会話キーごとに書き込みの後の通知をしたパス（書き込みの後の通知・セッションの開始が使用する）
    notified: NotifiedStore
    # 文書の MCP・読み取り API と管理の MCP の専用の実行スロット
    slots: ExecutionSlots
    # 文書の MCP の実行スロットに入る前に、同じリポジトリ・同じ配信元への書き込みを 1 つずつ通す（書き込み）
    write_gates: WriteGates


def _report_invalid(error: TerminalConfigInvalidError) -> None:
    """端末の設定の違反を、標準エラーに 1 行ずつ出す。"""
    if error.violations:
        for violation in error.violations:
            print(f"{error.file}: {violation.path}: {violation.rule}", file=sys.stderr)
    else:
        print(error.message, file=sys.stderr)


def _report_port(bind: str, port: int) -> None:
    """ポートが使用中のことを標準エラーに出す。"""
    print(
        f"{bind}:{port} は使用中です。PROJECT_INDEX_PORT で別のポートを指定できます",
        file=sys.stderr,
    )


def run_serve(args: argparse.Namespace) -> int:
    """端末の設定を読み、配信元を配線して待ち受け、停止の合図まで動く。"""
    import uvicorn

    from project_index.server.app import build_app

    try:
        settings = load_settings()
        terminal = load_terminal_config(settings.config_file, settings=settings)
    except SettingsEnvInvalidError as error:
        for violation in error.violations:
            print(violation.rule, file=sys.stderr)
        return EXIT_CONFIG_INVALID
    except TerminalConfigInvalidError as error:
        _report_invalid(error)
        return EXIT_CONFIG_INVALID
    port = terminal.listen_port
    log_handlers = setup_logging(terminal.log_dir, level=terminal.log_level)
    log_unknown_keys(terminal)
    try:
        try:
            check_port(terminal.bind, port)
        except PortInUseError:
            _report_port(terminal.bind, port)
            return EXIT_PORT_IN_USE
        try:
            handlers = build_handlers(terminal, settings)
        except PromptInvalidError as error:
            for problem in error.problems:
                print(problem.line(), file=sys.stderr, flush=True)
            return EXIT_PROMPT_INVALID
        app = build_app(handlers)
        print(f"http://{terminal.bind}:{port}/", flush=True)
        start_loading(handlers)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=terminal.bind,
                port=port,
                log_config=None,
                # 処理中の要求を待つ上限（スクリプトの実行が一番長い要求になる）
                timeout_graceful_shutdown=int(terminal.script_timeout_sec * SHUTDOWN_WAIT_FACTOR),
            )
        )
        handlers.restart.attach(server)
        server.run()
        if not server.started:
            # 確かめた後に他のプロセスがポートを取った
            _report_port(terminal.bind, port)
            return EXIT_PORT_IN_USE
        # 再起動を要求されて止まったときは、同じプロセスを `serve` で置き換える
        if handlers.restart.requested:
            close_logging(log_handlers)
            os.execv(sys.executable, [sys.executable, *SERVE_ARGV])  # noqa: S606
            return 0
        # 再起動の要求が無い停止: 実行スロットに終わらないスレッドが残っていても、
        # インタープリタの終了でその終わりを待たずに終える
        close_logging(log_handlers)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
        return 0
    finally:
        close_logging(log_handlers)


def start_loading(handlers: Handlers) -> threading.Thread:
    """配信元の行ごとの読み込みと、全ての行の後の検査とリビジョンの書き出しを裏のスレッドで始める。"""

    def work() -> None:
        try:
            handlers.registry.load(handlers.terminal)
            # 検査と書き出しは裏で流し、待たない
            check_and_export_later(
                handlers.registry.served(),
                store=handlers.store,
                checks=handlers.checks,
                snapshots=handlers.snapshots,
            )
            for source in handlers.registry.docs_served():
                # 組み込みの配信元は、端末の設定の行と見分けられるように印を付ける
                print(f"{source.id}（組み込み）" if source.builtin else source.id, flush=True)
        except Exception:
            logger.exception("配信元の読み込みに失敗した")

    thread = threading.Thread(target=work, name="project-index-loading", daemon=True)
    thread.start()
    return thread


def check_port(bind: str, port: int) -> None:
    """待ち受けのアドレスとポートで待ち受けられるかを、一度 bind して確かめる。"""
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        # uvicorn と同じく SO_REUSEADDR を付け、閉じたばかりの接続が残るポートは使用中にしない
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind, port))
        except OSError as error:
            if error.errno in BIND_ERRORS:
                raise PortInUseError(bind, port) from error
            raise


def build_handlers(terminal: TerminalConfig, settings: Settings) -> Handlers:
    """端末の設定から部品を 1 回だけ作り、配線済みの関数にする（配信元は読まない）。"""
    from project_index.features.convert.service import ConvertService
    from project_index.features.describe.source_checks import SourceChecks
    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.locks import RepositoryLocks, SourceLocks, WriteGates

    # プロンプトの YAML が違反するときは、state_dir を作る前に止める
    prompts = load_prompts(prompts_dir(settings), required=[*mcp_prompt_ids(), NOTICE_PROMPT_ID])
    state_dir = terminal.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    # C の解析を使用できない: Python 実装で読み続ける（読み込みが遅くなる）
    if not c_loader_available():
        logger.warning(
            "YAML の C の解析を使用できないため Python 実装で読む（ruamel.yaml.clib を入れ直す）"
        )
    # 裏の処理の関所は 1 つだけ作り、書き出し・文書のストア・検査・配信元の一覧で共有する
    gate = BackgroundGate()
    snapshots = SnapshotStore(state_dir / "snapshots", gate=gate)
    store = DocumentStore(snapshots, gate=gate)
    converter = ConvertService(state_dir / "converted", store, terminal.script_timeout_sec)
    seen = SeenStore(state_dir / "seen.sqlite3", terminal.seen_retention_days)
    checker = DocumentChecker(store, terminal.script_timeout_sec)
    checks = SourceChecks(on_checked=log_source_check, gate=gate)

    def on_rebuilt(source: ServedSource) -> None:
        discard_source_caches(
            [source],
            store=store,
            checker=checker,
            converter=converter,
            checks=checks,
            snapshots=snapshots,
        )

    registry = SourceRegistry(on_rebuilt=on_rebuilt, loading=True, gate=gate)

    def reload(new_terminal: TerminalConfig) -> list[SourceStatus]:
        statuses = reload_sources(
            new_terminal,
            registry=registry,
            store=store,
            checker=checker,
            converter=converter,
            checks=checks,
            snapshots=snapshots,
        )
        # 端末の設定の API が起動時の一覧ではなく保存した一覧を返すよう、起動時の端末の設定の一覧を差し替える
        terminal.sources[:] = new_terminal.sources
        # 引数なしの describe と端末の設定の API が、再読み込みした端末の設定の知らないキーを返すよう差し替える
        terminal.unknown_keys[:] = new_terminal.unknown_keys
        # 起動時の配信元の読み込みは起動の端末の設定のままで、知らないキーは起動のときに書いている
        if new_terminal is not terminal:
            log_unknown_keys(new_terminal)
        return statuses

    def reload_changed(new_terminal: TerminalConfig) -> list[SourceStatus]:
        statuses = reload_changed_sources(
            new_terminal,
            registry=registry,
            store=store,
            checker=checker,
            converter=converter,
            checks=checks,
            snapshots=snapshots,
        )
        # 端末の設定の API が起動時の一覧ではなく書き換えた一覧を返すよう、起動時の端末の設定の一覧を差し替える
        terminal.sources[:] = new_terminal.sources
        # 引数なしの describe と端末の設定の API が、書き換えた端末の設定の知らないキーを返すよう差し替える
        terminal.unknown_keys[:] = new_terminal.unknown_keys
        log_unknown_keys(new_terminal)
        return statuses

    return Handlers(
        terminal=terminal,
        settings=settings,
        registry=registry,
        store=store,
        snapshots=snapshots,
        converter=converter,
        seen=seen,
        locks=SourceLocks(),
        repo_locks=RepositoryLocks(),
        settings_lock=threading.Lock(),
        checker=checker,
        reload_sources=reload,
        restart=RestartControl(running_commit=read_head(terminal.clone)),
        prompts=prompts,
        checks=checks,
        reload_changed=reload_changed,
        gate=gate,
        notified=NotifiedStore(),
        slots=ExecutionSlots(),
        write_gates=WriteGates(),
    )
