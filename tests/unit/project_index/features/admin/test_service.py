from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from project_index.features.admin.service import (
    _source_states,
    get_status,
    reload_config,
    version_state,
)
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.types import (
    SourceEntry,
    TerminalConfig,
    TerminalConfigInvalidError,
)
from project_index.features.sources import registry as registry_module
from project_index.features.sources import reload_rows as reload_rows_module
from project_index.features.sources.registry import SourceRegistry
from project_index.main import build_handlers
from project_index.shared.settings import load_settings
from tests.unit.project_index.features.admin.conftest import (
    admin_handlers,
    wait_checked,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import SyncReport
    from project_index.features.settings.types import SourceStatus
    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers


BROKEN_CONFIG = "name: {name}\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"


def test_get_status(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """配信中・検証で外した・無効の配信元を並べる（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    write_files(tmp_path / "broken", {"project-index.yaml": BROKEN_CONFIG.format(name="broken")})
    off = make_source_dir("off")
    handlers = admin_handlers(
        make_terminal_config,
        make_entry(str(alpha), source_id="alpha"),
        make_entry(str(tmp_path / "broken" / "project-index.yaml"), source_id="broken"),
        make_entry(str(off), source_id="off", enabled=False),
        port=8790,
        listen_port=8790,
    )
    handlers.restart.running_commit = "5fd0f9a0123456789abcdef0123456789abcdef0"
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.address == "http://127.0.0.1:8790/"
    assert status.commit == "5fd0f9a0123456789abcdef0123456789abcdef0"
    assert [(item.id, item.status) for item in status.sources] == [
        ("alpha", "serving"),
        ("broken", "not_served"),
        ("off", "disabled"),
    ]
    assert status.sources[0].sync is not None
    assert status.sources[0].sync.unindexed_files == 1
    assert status.sources[1].sync is None
    assert status.sources[2].sync is None


def _no_check(source_id: str) -> None:
    """検査の結果を持たない偽物。"""
    del source_id


def test_get_status_when_running(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """実行中の要求を返す（正常系）。"""
    # 準備
    sample = make_source_dir("sample")
    handlers = admin_handlers(make_terminal_config, make_entry(str(sample), source_id="sample"))
    # 実行
    with handlers.slots.request("write_docs", sources=["sample"]):
        status = get_status(handlers)
    # 検証
    assert [(item.tool, item.sources, item.executor) for item in status.running] == [
        ("write_docs", ["sample"], "docs")
    ]


def test_get_status_when_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
    make_handlers: Callable[..., Handlers],
) -> None:
    """読み込み中は配信元を待たずに、読み込み済みの行と loading の行を返す（正常系）。"""
    # 準備
    entered = threading.Event()
    release = threading.Event()

    def load_source(
        entry: SourceEntry,
        *,
        index: int,
        lookup: object,
        unit: object = None,
        exclusion_check: object,
    ) -> tuple[ServedSource, SourceStatus]:
        del lookup
        if entry.id == "beta":
            entered.set()
            release.wait(timeout=10)
        return make_served_source(id=entry.id), make_status(entry.id, index)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", load_source)
    terminal = make_terminal_config(
        sources=[
            make_entry("/tmp/alpha/project-index.yaml", source_id="alpha"),
            make_entry("/tmp/beta/project-index.yaml", source_id="beta"),
        ]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    entered.wait(timeout=10)
    registry._row_waiters._rows_done[0].wait(timeout=10)
    handlers = make_handlers(
        terminal=terminal,
        registry=registry,
        checks=SimpleNamespace(checking=False, get=_no_check),
        snapshots=SimpleNamespace(exporting=False),
    )
    # 実行
    status = get_status(handlers)
    release.set()
    worker.join(timeout=10)
    # 検証
    assert status.loading is True
    assert [(source.id, source.status) for source in status.sources] == [
        ("alpha", "serving"),
        ("beta", "loading"),
    ]


def test_get_status_when_port_env(
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """PROJECT_INDEX_PORT のポートをアドレスに使う（正常系）。"""
    # 準備
    handlers = admin_handlers(make_terminal_config, listen_port=8799)
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.address == "http://127.0.0.1:8799/"


def test_reload_config(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """追加・削除・配信していない配信元を返す（正常系）。"""
    # 準備
    paths = {name: make_source_dir(name) for name in ("a", "b", "c")}
    write_files(tmp_path / "d", {"project-index.yaml": BROKEN_CONFIG.format(name="d")})
    paths["d"] = tmp_path / "d" / "project-index.yaml"
    rows = {name: {"id": name, "config": str(path)} for name, path in paths.items()}
    handlers = make_real_handlers(write_settings([rows["a"], rows["b"]]))
    write_settings([rows["b"], rows["c"], rows["d"]])
    # 実行
    result = reload_config(handlers)
    # 検証
    assert result.added == ["c"]
    assert result.removed == ["a"]
    assert [item.id for item in result.not_served] == ["d"]
    assert [item.id for item in result.sources] == ["b", "c", "d"]


def test_reload_config_when_invalid(
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """端末の設定が違反する（異常系）。"""
    # 準備
    row = {"id": "a", "config": str(make_source_dir("a"))}
    handlers = make_real_handlers(write_settings([row]))
    before = handlers.registry.statuses()
    write_settings([row], port="abc")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError):
        reload_config(handlers)
    assert handlers.registry.statuses() == before


def test_reload_config_when_checked_before_response(
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """応答を組み立てる前に裏の検査が済んでも、再読み込みした配信元の `sync` を持たない（正常系）。"""
    # 準備
    from dataclasses import replace

    row = {"id": "a", "config": str(make_source_dir("a"))}
    handlers = make_real_handlers(write_settings([row]))
    wait_checked(handlers)
    reload_sources = handlers.reload_sources

    def reload_and_wait(terminal: TerminalConfig) -> list[SourceStatus]:
        statuses = reload_sources(terminal)
        wait_checked(handlers)
        return statuses

    handlers = replace(handlers, reload_sources=reload_and_wait)
    # 実行
    result = reload_config(handlers)
    # 検証
    assert handlers.checks.get("a") is not None
    assert [(item.id, item.sync) for item in result.sources] == [("a", None)]


def test_source_states(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """状態ごとに持つ値を分ける（正常系）。"""
    # 準備
    old = make_source_dir("old", version="0")
    write_files(tmp_path / "broken", {"project-index.yaml": BROKEN_CONFIG.format(name="broken")})
    off = make_source_dir("off")
    handlers = admin_handlers(
        make_terminal_config,
        make_entry(str(old), source_id="old"),
        make_entry(str(tmp_path / "broken" / "project-index.yaml"), source_id="broken"),
        make_entry(str(off), source_id="off", enabled=False),
    )
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [state.id for state in states] == ["old", "broken", "off"]
    assert states[0].version_state == "old"
    assert states[0].sync is not None
    assert states[1].errors[0].startswith("documents[0].paths: ")
    assert states[1].version_state is None
    assert states[1].sync is None
    assert states[2].errors == []
    assert states[2].sync is None


@pytest.mark.parametrize(
    ("mine", "current", "expected"),
    [
        pytest.param("1", "1", "current", id="same"),
        pytest.param("1", "2", "old", id="older"),
        pytest.param("3", "2", "newer", id="newer"),
    ],
)
def test_version_state(mine: str, current: str, expected: str) -> None:
    """同じ・古い・新しいを分ける（正常系）。"""
    # 実行
    result = version_state(mine, current)
    # 検証
    assert result == expected


def test_version_state_when_not_integer() -> None:
    """整数でない（異常系）。"""
    # 実行・検証
    with pytest.raises(ValueError, match="invalid literal"):
        version_state("a", "1")


def test_source_states_when_not_checked(
    monkeypatch: pytest.MonkeyPatch,
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """検査が済んでいない配信元は同期の件数を持たず、ファイルをたどらない（正常系）。"""
    # 準備
    from project_index.features.admin import service as service_module

    alpha = make_source_dir("alpha", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(alpha), source_id="alpha")])
    handlers = build_handlers(terminal, load_settings())
    handlers.registry.reload(terminal)
    calls: list[str] = []

    def failing_check_sync(store: DocumentStore, source: ServedSource) -> SyncReport:
        calls.append(source.id)
        msg = "check_sync を呼んだ"
        raise AssertionError(msg)

    monkeypatch.setattr(service_module, "check_sync", failing_check_sync, raising=False)
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [(state.id, state.status) for state in states] == [("alpha", "serving")]
    assert states[0].sync is None
    assert calls == []


def test_source_states_without_refresh(
    monkeypatch: pytest.MonkeyPatch,
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """配信元ごとの `default_ref` の commit を確かめず、いま配信中の組を読む（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(alpha), source_id="alpha")])
    handlers = build_handlers(terminal, load_settings())
    handlers.registry.reload(terminal)
    [served] = handlers.registry.served()
    calls: list[str] = []

    def failing_get(source_id: str) -> ServedSource:
        calls.append(source_id)
        msg = "registry.get を呼んだ"
        raise AssertionError(msg)

    monkeypatch.setattr(handlers.registry, "get", failing_get)
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [(state.id, state.status) for state in states] == [("alpha", "serving")]
    assert states[0].config_version == served.config.version
    assert calls == []


def test_source_states_without_sync(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """同期の件数を含めない指定では、検査の結果があっても `sync` を持たない（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    handlers = admin_handlers(make_terminal_config, make_entry(str(alpha), source_id="alpha"))
    assert handlers.checks.get("alpha") is not None
    # 実行
    states = _source_states(handlers, with_sync=False)
    # 検証
    assert [(state.id, state.status, state.sync) for state in states] == [
        ("alpha", "serving", None)
    ]


def test_get_status_when_checking_and_exporting(
    make_handlers: Callable[..., Handlers],
) -> None:
    """裏の検査と書き出しの最中を返す（正常系）。"""
    # 準備
    handlers = make_handlers(
        registry=SourceRegistry(exclusion_check=search_exclude_violations),
        checks=SimpleNamespace(checking=True),
        snapshots=SimpleNamespace(exporting=True),
    )
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.checking is True
    assert status.exporting is True
    assert status.loading is False


def test_source_states_when_retrying(
    make_status: Callable[..., SourceStatus],
    make_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """再試行の理由を入れる（正常系）。"""
    # 準備
    statuses = [
        make_status("a", 0, retry_reason="documents[1].schema: 時間切れ"),
        make_status("b", 1, "not_served", retry_reason="sources[1]: 時間切れ"),
        make_status("c", 2),
    ]
    registry = SimpleNamespace(
        statuses=lambda: statuses,
        statuses_with_loading=lambda: statuses,
        served=lambda: [make_served_source(id="a"), make_served_source(id="c")],
    )
    # 実行
    states = _source_states(make_handlers(registry=registry), with_sync=False)
    # 検証
    assert [(state.id, state.retry_reason) for state in states] == [
        ("a", "documents[1].schema: 時間切れ"),
        ("b", "sources[1]: 時間切れ"),
        ("c", None),
    ]
