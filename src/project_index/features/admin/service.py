"""管理の MCP の `status`・`reload`・`check_project`・`try_convert`・`write_nav` の中身。"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from project_index.features.admin.types import (
    ExcludedRowItem,
    NotServedItem,
    ReloadResult,
    ServerStatus,
    SourceState,
    SyncCounts,
    TerminalState,
    VersionState,
)
from project_index.features.settings.query import SETTINGS_VERSION, load_terminal_config
from project_index.features.sources.types import SOURCE_CONFIG_VERSION
from project_index.shared.version import RUNNING_VERSION

if TYPE_CHECKING:
    from project_index.server.deps import Handlers

logger = logging.getLogger(__name__)


def version_state(mine: str, current: str) -> VersionState:
    """設定のバージョンを project-index が参照できるバージョンと比べる。"""
    left, right = int(mine), int(current)
    if left == right:
        return "current"
    return "old" if left < right else "newer"


def _source_states(
    handlers: Handlers, *, with_sync: bool = True, loading: bool = False
) -> list[SourceState]:
    """登録簿の状態を配信元の状態の行にする。"""
    states: list[SourceState] = []
    # 配信元ごとの `default_ref` の commit を確かめず、いま配信中の組を読む
    served = {source.id: source for source in handlers.registry.served()}
    # 読み込み中は、読み込みが終わっていない行を `loading` で並べる
    statuses = (
        handlers.registry.statuses_with_loading() if loading else handlers.registry.statuses()
    )
    for status in statuses:
        # 配信中だけ、設定のバージョンの新旧と索引の同期の件数を持つ
        if status.status == "serving" and status.id in served:
            source = served[status.id]
            config_version = source.config.version
            # 裏で実行した検査の最後の結果を読み、配信元のファイルはたどらない。
            # 同期の件数を含めない指定（再読み込みの応答）のときは結果を参照しない
            check = handlers.checks.get(status.id) if with_sync else None
            states.append(
                SourceState(
                    id=status.id,
                    status="serving",
                    errors=[],
                    config_version=config_version,
                    version_state=version_state(config_version, SOURCE_CONFIG_VERSION),
                    sync=None if check is None else SyncCounts.of(check.report),
                    excluded_rows=[ExcludedRowItem.of(row) for row in status.excluded_rows],
                    retry_reason=status.retry_reason,
                )
            )
            continue
        errors = [f"{item.path}: {item.rule}" for item in status.errors]
        states.append(
            SourceState(
                id=status.id,
                status=status.status,
                errors=errors,
                config_version=None,
                version_state=None,
                sync=None,
                retry_reason=status.retry_reason,
            )
        )
    return states


def get_status(handlers: Handlers) -> ServerStatus:
    """待ち受けのアドレス・バージョン・配信元ごとの状態を返す。"""
    port = handlers.terminal.listen_port
    loading = handlers.registry.loading
    return ServerStatus(
        address=f"http://{handlers.terminal.bind}:{port}/",
        version=RUNNING_VERSION,
        pid=os.getpid(),
        terminal=TerminalState(
            file=str(handlers.terminal.file),
            version_state=version_state(handlers.terminal.version, SETTINGS_VERSION),
        ),
        sources=_source_states(handlers, loading=loading),
        loading=loading,
        checking=handlers.checks.checking,
        exporting=handlers.snapshots.exporting,
        running=handlers.slots.running(),
        commit=handlers.restart.running_commit,
    )


def reload_config(handlers: Handlers) -> ReloadResult:
    """端末の設定と配信元の設定を再読み込みし、前後の差を返す。"""
    # 端末の設定の保存と同じロックの中で、一度に 1 つだけ再読み込みする
    with handlers.settings_lock:
        before = _serving_ids(handlers)
        terminal = load_terminal_config(handlers.terminal.file, settings=handlers.settings)
        statuses = handlers.reload_sources(terminal)
        after = [status.id for status in statuses if status.status == "serving"]
        result = ReloadResult(
            added=[source_id for source_id in after if source_id not in before],
            removed=[source_id for source_id in before if source_id not in after],
            not_served=[
                NotServedItem(
                    id=status.id, errors=[f"{item.path}: {item.rule}" for item in status.errors]
                )
                for status in statuses
                if status.status == "not_served"
            ],
            # 裏の検査が済んでいても、再読み込みの応答には同期の件数を含めない
            sources=_source_states(handlers, with_sync=False),
        )
    logger.info(
        "設定を再読み込みした（追加 %s・削除 %s・配信していない %s）",
        len(result.added),
        len(result.removed),
        len(result.not_served),
    )
    return result


def _serving_ids(handlers: Handlers) -> list[str]:
    """配信中の配信元の ID を `sources[]` の順に返す。"""
    return [status.id for status in handlers.registry.statuses() if status.status == "serving"]
