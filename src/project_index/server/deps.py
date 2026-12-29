"""配線済みの関数の型と、ルートがそれを受け取る依存の注入。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, cast

from fastapi import Depends, Request

from project_index.features.convert.service import ConvertService
from project_index.features.describe.source_checks import SourceChecks
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.lifecycle.control import RestartControl
from project_index.features.post_write.judge_pool import JudgePool
from project_index.features.post_write.notified import NotifiedStore
from project_index.features.prompt_doc.runtime import PromptSet
from project_index.features.seen.store import SeenStore
from project_index.features.settings.types import SourceStatus, TerminalConfig
from project_index.features.sources.registry import SourceRegistry
from project_index.features.validation.service import DocumentChecker
from project_index.features.write.locks import RepositoryLocks, SourceLocks, WriteGates
from project_index.shared.background import BackgroundGate
from project_index.shared.runtime import ExecutionSlots
from project_index.shared.settings import Settings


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
    # 書き込みの後の通知の判定を動かす子プロセス（アプリの寿命が起動と終了を受け持つ）
    judges: JudgePool


def get_handlers(request: Request) -> Handlers:
    """アプリの組み立てが `app.state.handlers` に入れた配線済みの関数を返却する。"""
    # `app.state` の値は `Any` のため、型を決めるのはこの関数だけにする
    return cast("Handlers", request.app.state.handlers)


type HandlersDep = Annotated[Handlers, Depends(get_handlers)]
