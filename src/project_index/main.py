"""`project-index serve` の処理と部品の配線。"""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any

from project_index.features.describe.source_checks import SourceChecks
from project_index.features.lifecycle.control import RestartControl
from project_index.features.lifecycle.types import SERVE_ARGV, SHUTDOWN_WAIT_FACTOR
from project_index.features.post_write.notified import NotifiedStore
from project_index.features.post_write.types import NOTICE_PROMPT_ID
from project_index.features.prompt_doc.runtime import PromptSet, load_prompts, prompts_dir
from project_index.features.prompt_doc.types import PromptInvalidError
from project_index.features.settings.query import (
    config_path,
    listen_port,
    load_terminal_config,
    log_unknown_keys,
)
from project_index.features.settings.types import TerminalConfig, TerminalConfigInvalidError
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import ServedSource, SourceStatus
from project_index.server.mcp.prompt_ids import mcp_prompt_ids
from project_index.shared.background import BackgroundGate
from project_index.shared.runtime import ExecutionSlots
from project_index.shared.version import read_head
from project_index.shared.yaml_io import c_loader_available

if TYPE_CHECKING:
    import argparse

    from project_index.features.convert.service import ConvertService
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.validation.service import DocumentChecker

EXIT_CONFIG_INVALID = 2
EXIT_PORT_IN_USE = 3
EXIT_PROMPT_INVALID = 4
EXIT_ROOT_NOT_FOUND = 2
EXIT_FILES_YAML_INVALID = 2
LOG_FILE = "project-index.log"
LOG_MAX_BYTES = 5_000_000
LOG_BACKUPS = 3
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
BIND_ERRORS = (errno.EADDRINUSE, errno.EACCES)

logger = logging.getLogger(__name__)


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
    registry: SourceRegistry
    store: Any
    snapshots: Any
    converter: Any
    seen: Any
    locks: Any
    # 直コミットをリポジトリごとに 1 つずつにする（書き込み）
    repo_locks: Any
    settings_lock: threading.Lock
    checker: Any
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
    write_gates: Any


class _ClosedDropRotatingFileHandler(RotatingFileHandler):
    """閉じた後に届いたログを捨て、ファイルを開き直さない `RotatingFileHandler`。

    root のロガーから除外する前にハンドラーを掴んだ裏のスレッドが、閉じた後にログを出しても、
    閉じられないファイルを残さない。
    """

    # 閉じたか。`self.lock` の中で `close()` が記録し、`emit` が参照する
    _closed_for_emit: bool = False

    def close(self) -> None:
        """閉じたことを記録してから、ファイルを閉じる。"""
        # `self.lock` は RLock なので、`super().close()` が同じロックを取り直せる
        self.acquire()
        try:
            self._closed_for_emit = True
            super().close()
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        """閉じた後なら記録を捨て、閉じる前ならファイルへ出力する。"""
        # 閉じたか（`close()` と同じ `self.lock` の中で呼ばれるので、閉じる処理と競合しない）
        if self._closed_for_emit:
            # 閉じた後: 開き直さずに捨てる
            return
        super().emit(record)


def _setup_logging(log_dir: Path) -> list[logging.Handler]:
    """ログを標準エラーと `{log_dir}/project-index.log` に書く設定にし、足したハンドラを返す。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT)
    handlers: list[logging.Handler] = [
        logging.StreamHandler(sys.stderr),
        _ClosedDropRotatingFileHandler(
            log_dir / LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        ),
    ]
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    return handlers


def _close_logging(log_handlers: list[logging.Handler]) -> None:
    """足したログのハンドラを外して閉じる。"""
    root = logging.getLogger()
    for handler in log_handlers:
        root.removeHandler(handler)
        handler.close()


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
        terminal = load_terminal_config(config_path(os.environ))
        port = listen_port(terminal, os.environ)
    except TerminalConfigInvalidError as error:
        _report_invalid(error)
        return EXIT_CONFIG_INVALID
    log_handlers = _setup_logging(terminal.log_dir)
    log_unknown_keys(terminal)
    try:
        try:
            check_port(terminal.bind, port)
        except PortInUseError:
            _report_port(terminal.bind, port)
            return EXIT_PORT_IN_USE
        try:
            handlers = build_handlers(terminal)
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
            _close_logging(log_handlers)
            os.execv(sys.executable, [sys.executable, *SERVE_ARGV])  # noqa: S606
            return 0
        # 再起動の要求が無い停止: 実行スロットに終わらないスレッドが残っていても、
        # インタープリタの終了でその終わりを待たずに終える
        _close_logging(log_handlers)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
        return 0
    finally:
        _close_logging(log_handlers)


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


def build_handlers(terminal: TerminalConfig) -> Handlers:
    """端末の設定から部品を 1 回だけ作り、配線済みの関数にする（配信元は読まない）。"""
    from project_index.features.convert.service import ConvertService
    from project_index.features.describe.source_checks import SourceChecks
    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.locks import RepositoryLocks, SourceLocks, WriteGates

    # プロンプトの YAML が違反するときは、state_dir を作る前に止める
    prompts = load_prompts(prompts_dir(os.environ), required=[*mcp_prompt_ids(), NOTICE_PROMPT_ID])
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


def reload_sources(
    terminal: TerminalConfig,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> list[SourceStatus]:
    """配信元の一覧を再読み込みし、配信元の内容をキャッシュした部品のキャッシュを捨てる。"""
    statuses = registry.reload(terminal)
    # 裏の検査と書き出しは待たない
    discard_source_caches(
        registry.served(),
        store=store,
        checker=checker,
        converter=converter,
        checks=checks,
        snapshots=snapshots,
    )
    return statuses


def reload_changed_sources(
    terminal: TerminalConfig,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> list[SourceStatus]:
    """配信元の一覧の変わった行だけを再読み込みし、新しく読んだ配信元だけでキャッシュを作り直す。"""
    before = {id(source) for source in registry.served()}
    statuses = registry.reload_changed(terminal)
    # 使い回した配信元は検査のキャッシュが今のままなので、新しく読んだ配信元だけを検査する
    fresh = [source for source in registry.served() if id(source) not in before]
    discard_source_caches(
        fresh,
        store=store,
        checker=checker,
        converter=converter,
        checks=checks,
        snapshots=snapshots,
    )
    return statuses


def discard_source_caches(
    sources: list[ServedSource],
    *,
    store: DocumentStore,
    checker: DocumentChecker,
    converter: ConvertService,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """配信元の内容をキャッシュした部品のキャッシュと検査の結果を捨て、裏で検査と書き出しを始める。"""
    store.clear()
    checker.clear()
    converter.clear()
    # 応答の索引の同期の件数を検査の前の状態（null）にする
    checks.forget(source.id for source in sources)
    return check_and_export_later(sources, store=store, checks=checks, snapshots=snapshots)


def check_and_export_later(
    sources: list[ServedSource],
    *,
    store: DocumentStore,
    checks: SourceChecks,
    snapshots: SnapshotStore,
) -> threading.Thread:
    """渡した配信元を裏で検査し、検査の終了を待たずに Git の配信元の default_ref の commit を裏で書き出す。"""
    checks.refresh_later(store, sources)
    # Git の配信元だけが default_ref の commit を持つ
    targets = [
        (source.repo_root, source.config_commit)
        for source in sources
        if source.repo_root is not None and source.config_commit is not None
    ]
    return snapshots.checkout_later(targets)


def log_source_check(source: ServedSource, check: SourceCheck) -> None:
    """1 つの配信元の検査の結果のうち、ずれと警告をログに書く。"""
    report = check.report
    for label, values in (
        ("metadata の列の欠け", report.missing_refs),
        ("管理用の YAML に無いファイル", report.unindexed_files),
        ("ファイルが無い行", report.missing_body_files),
        ("どの文書にも該当しない関連", report.unresolved_related),
        ("2 つ以上の行が文書にするファイル", report.duplicate_files),
        ("ID が重なる文書", report.duplicate_ids),
        ("SQLite の表の行の警告", report.sqlite_warnings),
    ):
        if values:
            logger.warning(
                "%s: %s %d 件: %s", report.source_id, label, len(values), "、".join(values)
            )
    for violation in report.alias_violations:
        logger.warning(
            "%s: エイリアスのキーの違反: %s: %s: %s",
            report.source_id,
            violation.doc,
            violation.path,
            violation.rule,
        )
    for warning in check.nav:
        logger.warning("%s: nav: %s: %s", source.id, warning.path, warning.rule)


def run_files(args: argparse.Namespace) -> int:
    """`project-index files` の解析結果で範囲を集め、載せるファイルを 1 行ずつ出す。"""
    from project_index.features.documents.indexable import indexable_files

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for path in indexable_files(
        root, args.paths, exclude=args.exclude, exclude_paths=args.exclude_path
    ):
        print(path)
    return 0


def run_outline(args: argparse.Namespace) -> int:
    """`project-index outline` の解析結果でアウトラインを取り出し、1 ファイル 1 行の JSON で出す。"""
    from project_index.features.outline.service import outline_files, to_json_line

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for outline in outline_files(root, args.paths, exclude=args.exclude):
        print(to_json_line(outline))
    return 0


def run_links(args: argparse.Namespace) -> int:
    """`project-index links` の解析結果で本文が指すファイルを集め、1 ファイル 1 行の JSON で出す。"""
    from project_index.features.links.service import links_files, to_json_line

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for file_links in links_files(root, args.paths, exclude=args.exclude):
        print(to_json_line(file_links))
    return 0


def run_skew(args: argparse.Namespace) -> int:
    """`project-index skew` の解析結果で行を読み、偏りを 1 つの JSON で出す。"""
    from project_index.features.skew.service import find_skew, load_rows, to_json
    from project_index.features.skew.types import SkewInputError

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        rows, draft_paths = load_rows(root, args.files_yaml, draft=args.draft)
    except SkewInputError as error:
        print(f"{error.path}: {error.reason}", file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    result = find_skew(rows, draft_paths=draft_paths, only_draft=args.only_draft)
    print(to_json(result))
    return 0


def run_changed(args: argparse.Namespace) -> int:
    """`project-index changed` の解析結果で変わったファイルを集め、起点とあわせて JSON で出す。"""
    from project_index.features.checkpoint import changed as changed_module
    from project_index.features.checkpoint.types import FilesYamlNotFoundError

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        result = changed_module.find_changed(root, args.files_yaml)
    except FilesYamlNotFoundError as error:
        print(str(error), file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    except ValueError as error:
        # 確認の時点の形が違う: キーと期待する型を示して終える
        print(f"{root / args.files_yaml}: checkpoint の {error}", file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    if result.missing_commit is not None:
        print(
            f"記録した commit {result.missing_commit} が無いため、"
            f"起点を {result.base.kind.value} に切り替えました",
            file=sys.stderr,
        )
    payload = {
        "base": {"kind": result.base.kind.value, "value": result.base.value},
        "files": list(result.files),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def run_checkpoint(args: argparse.Namespace) -> int:
    """`project-index checkpoint` の解析結果で確認の時点を記録し、記録した値を JSON で出す。"""
    from project_index.features.checkpoint import record as record_module
    from project_index.features.checkpoint.types import (
        FilesYamlNotFoundError,
        ReviewedFileNotFoundError,
    )

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        checkpoint = record_module.record_checkpoint(
            root, args.files_yaml, reviewed=args.reviewed, now=datetime.now(UTC)
        )
    except (FilesYamlNotFoundError, ReviewedFileNotFoundError) as error:
        print(str(error), file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    # Git の配信元は commit と reviewed、Git 管理外は checked_at を出す
    if checkpoint.commit is not None:
        payload: dict[str, object] = {
            "commit": checkpoint.commit,
            "reviewed": [
                {"path": item.path, "sha256": item.sha256} for item in checkpoint.reviewed
            ],
        }
    else:
        checked_at = checkpoint.checked_at.isoformat() if checkpoint.checked_at else None
        payload = {"checked_at": checked_at}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def run_migrate(args: argparse.Namespace) -> int:
    """`project-index migrate` の解析結果で対象を決め、当てる手順を表示するか当てる。"""
    from project_index.features.migrate.service import (
        apply_migration,
        plan_migration,
        resolve_target,
    )
    from project_index.features.migrate.types import MigrationError

    try:
        target = resolve_target(args.source, env=os.environ)
        data, steps = plan_migration(target)
        # 手順を表示するだけで、書き換えない
        if args.plan:
            for step in steps:
                suffix = " [destructive]" if step.destructive else ""
                print(f"{step.version}: {step.description}{suffix}")
            return 0
        # `--record` は手順を当てず、バージョンだけを書き換える
        if args.record:
            backup = apply_migration(
                target, data, [], allow_destructive=False, now=datetime.now(UTC)
            )
            print(
                f"{target.file} の version を {target.current} にしました（バックアップ: {backup}）"
            )
            return 0
        if not steps:
            print(f"移し替えは要りません（version {target.current}）")
            return 0
        backup = apply_migration(
            target,
            data,
            steps,
            allow_destructive=args.allow_destructive,
            now=datetime.now(UTC),
        )
        print(
            f"{target.file} を version {target.current} に移し替えました（バックアップ: {backup}）"
        )
        return 0
    except MigrationError as error:
        print(str(error), file=sys.stderr)
        return error.exit_code
