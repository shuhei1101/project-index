from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.types import ExcludedRow, SourceStatus
from project_index.features.sources import registry as registry_module
from project_index.features.sources import reload_rows as reload_rows_module
from project_index.features.sources import retry_queue as retry_queue_module
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import ServedSource
from project_index.shared.background import BackgroundGate
from project_index.shared.deadline import (
    RequestLimits,
    current_request_limits,
    request_limits,
    start_deadline,
)
from project_index.shared.errors import SourceNotServedError, UnknownSourceError, Violation

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager

    from project_index.features.settings.types import SourceEntry, TerminalConfig
    from project_index.features.sources.schema_ref import SchemaRefLookup

type LoadResult = tuple[ServedSource | None, SourceStatus]


def test_source_registry_reload(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """状態を行の順に返す（正常系）。"""
    # 準備
    results: list[LoadResult] = [
        (make_served_source(id="a"), make_status("a", 0)),
        (
            None,
            make_status(
                "b",
                1,
                "not_served",
                errors=[Violation(path="documents[0].paths", rule="必須のキーが無い")],
            ),
        ),
        (None, make_status("c", 2, "disabled")),
    ]

    def fake_load(
        entry: object,
        *,
        index: int,
        lookup: object = None,
        unit: object = None,
        exclusion_check: object,
    ) -> object:
        return results[index]

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", fake_load)
    terminal = make_terminal_config(
        sources=[make_entry(f"/tmp/{name}/project-index.yaml", source_id=name) for name in "abc"]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    # 実行
    statuses = registry.reload(terminal)
    # 検証
    assert [status.status for status in statuses] == ["serving", "not_served", "disabled"]
    assert len(registry.served()) == 1


def test_source_registry_reload_when_duplicate_name(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """既定の ID が重なる（正常系）。"""

    # 準備
    def fake_load(
        entry: object,
        *,
        index: int,
        lookup: object = None,
        unit: object = None,
        exclusion_check: object,
    ) -> object:
        return make_served_source(id="a"), make_status("a", index)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", fake_load)
    terminal = make_terminal_config(
        sources=[make_entry("/tmp/x/project-index.yaml"), make_entry("/tmp/y/project-index.yaml")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    # 実行
    statuses = registry.reload(terminal)
    # 検証
    assert statuses[1].status == "not_served"
    assert [error.path for error in statuses[1].errors] == ["sources[1].id"]
    assert [error.rule for error in statuses[1].errors] == ["a は既に使用されています"]


def test_source_registry_reload_when_reading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """再読み込みの間は古い一覧で応える（正常系）。"""
    # 準備
    old = make_served_source(id="a", root=tmp_path / "old")
    new = make_served_source(id="a", root=tmp_path / "new")
    entered = threading.Event()
    release = threading.Event()
    served: list[ServedSource] = [old, new]

    def blocking_load(
        entry: SourceEntry,
        *,
        index: int,
        lookup: object = None,
        unit: object = None,
        exclusion_check: object,
    ) -> LoadResult:
        source = served.pop(0)
        if source is new:
            entered.set()
            release.wait(timeout=10)
        return source, make_status("a", index)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", blocking_load)
    terminal = make_terminal_config(
        sources=[make_entry("/tmp/a/project-index.yaml", source_id="a")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    worker = threading.Thread(target=registry.reload, args=(terminal,))
    worker.start()
    entered.wait(timeout=10)
    # 実行
    during = registry.get("a")
    release.set()
    worker.join(timeout=10)
    after = registry.get("a")
    # 検証
    assert during.root == tmp_path / "old"
    assert after.root == tmp_path / "new"


def test_source_registry_get(
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """配信中を引く（正常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    source = make_served_source(id="a")
    registry._snapshot = ({"a": source}, [make_status("a", 0)])
    # 実行
    result = registry.get("a")
    # 検証
    assert result is source


def test_source_registry_get_when_not_served(
    make_status: Callable[..., SourceStatus],
) -> None:
    """外した配信元（異常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    errors = [Violation(path="documents[0].paths", rule="必須のキーが無い")]
    registry._snapshot = ({}, [make_status("b", 0, "not_served", errors=errors)])
    # 実行・検証
    with pytest.raises(SourceNotServedError) as exc_info:
        registry.get("b")
    assert exc_info.value.violations == errors
    assert exc_info.value.disabled is False


def test_source_registry_get_when_unknown() -> None:
    """無い配信元（異常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    # 実行・検証
    with pytest.raises(UnknownSourceError):
        registry.get("z")


def test_source_registry_get_when_default_ref_moved(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """default_ref が進んだら組み立て直す（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    commit_all(
        root,
        {
            "project-index.yaml": sample_files["project-index.yaml"]
            + "  - id: kind_a\n    paths: [docs/a/*.yaml]\n    schema: schemas/a.schema.yaml\n",
            "schemas/a.schema.yaml": "title: a\ntype: object\n",
        },
    )
    # 実行
    first = registry.get("a")
    second = registry.get("a")
    # 検証
    assert [table.id for table in first.config.documents] == ["rules", "kind_a"]
    assert second is first


def test_source_registry_get_when_default_ref_moved_with_on_rebuilt(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """組み立て直した後の処理を呼ぶ（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    rebuilt: list[ServedSource] = []
    registry = SourceRegistry(on_rebuilt=rebuilt.append, exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    commit_all(
        root,
        {
            "project-index.yaml": sample_files["project-index.yaml"]
            + "  - id: kind_a\n    paths: [docs/a/*.yaml]\n    schema: schemas/a.schema.yaml\n",
            "schemas/a.schema.yaml": "title: a\ntype: object\n",
        },
    )
    # 実行
    first = registry.get("a")
    registry.get("a")
    # 検証
    assert rebuilt == [first]


def test_source_registry_get_when_rebuild_in_request(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """組み立て直しを要求の応答の上限で止めない（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    commit_all(root, {"docs/rule/doc-3.yaml": "id: doc-3\nname: 文書 3\n"})
    observed: list[RequestLimits | None] = []
    original = registry_module.load_source

    def recording(*args: object, **kwargs: object) -> LoadResult:
        observed.append(current_request_limits())
        return cast("Callable[..., LoadResult]", original)(*args, **kwargs)

    monkeypatch.setattr(registry_module, "load_source", recording)
    limits = RequestLimits(
        source_load=start_deadline("source_load_sec"),
        respond_by=start_deadline("docs_mcp_response_sec"),
    )
    # 実行
    with request_limits(limits):
        registry.get("a")
        after = current_request_limits()
    # 検証
    assert observed == [None]
    assert after is limits


def test_source_registry_refresh_later(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """裏で組み立て直し、待たずに戻る（正常系）。"""
    # 準備
    files = {
        **sample_files,
        "project-index.yaml": "when:\n  - 前の使う場面\n" + sample_files["project-index.yaml"],
    }
    root = git_repo(files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    commit_all(
        root,
        {"project-index.yaml": "when:\n  - 後の使う場面\n" + sample_files["project-index.yaml"]},
    )
    # 実行
    threads = registry.refresh_later(["a"])
    for thread in threads:
        thread.join(timeout=60)
    # 検証
    assert len(threads) == 1
    assert [source.config.when for source in registry.served()] == [["後の使う場面"]]


def test_source_registry_refresh_later_when_running(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認中の配信元は重ねて確認しない（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    original = reload_rows_module.resolve_ref

    def blocking_resolve_ref(repo_root: Path, ref: str, **kwargs: object) -> object:
        calls.append(ref)
        started.set()
        release.wait(timeout=60)
        return original(repo_root, ref, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(reload_rows_module, "resolve_ref", blocking_resolve_ref)
    # 実行
    first = registry.refresh_later(["a"])
    started.wait(timeout=60)
    second = registry.refresh_later(["a", "a"])
    release.set()
    for thread in first:
        thread.join(timeout=60)
    third = registry.refresh_later(["a"])
    for thread in third:
        thread.join(timeout=60)
    # 検証
    assert len(first) == 1
    assert second == []
    assert len(third) == 1
    assert len(calls) == 2


def test_source_registry_refresh_later_when_not_git(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """Git でない配信元と配信していない ID は確認しない（正常系）。"""
    # 準備
    config = make_source_dir("notes")
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="notes")])
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    # 実行
    threads = registry.refresh_later(["notes", "z"])
    # 検証
    assert threads == []


def test_source_registry_reload_when_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """初回の読み込みまで wait_loaded を待たせ、スレッドは持たない（正常系）。"""
    # 準備
    entered = threading.Event()
    release = threading.Event()

    def blocking_load(
        entry: SourceEntry,
        *,
        index: int,
        lookup: object = None,
        unit: object = None,
        exclusion_check: object,
    ) -> LoadResult:
        entered.set()
        release.wait(timeout=10)
        return make_served_source(id="a"), make_status("a", index)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", blocking_load)
    terminal = make_terminal_config(
        sources=[make_entry("/tmp/a/project-index.yaml", source_id="a")]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    observed: dict[str, object] = {}

    async def scenario() -> None:
        waiters = [asyncio.ensure_future(registry.wait_loaded()) for _ in range(2)]
        await asyncio.sleep(0)
        worker = threading.Thread(target=registry.reload, args=(terminal,))
        worker.start()
        await asyncio.to_thread(entered.wait, 10)
        await asyncio.sleep(0.05)
        observed["loading_before"] = registry.loading
        observed["done_before"] = [waiter.done() for waiter in waiters]
        observed["statuses_before"] = registry.statuses()
        observed["served_before"] = registry.served()
        release.set()
        await asyncio.wait_for(asyncio.gather(*waiters), timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert observed["loading_before"] is True
    assert observed["done_before"] == [False, False]
    assert observed["statuses_before"] == []
    assert observed["served_before"] == []
    assert registry.get("a").id == "a"
    assert len(registry.served()) == 1
    assert registry.loading is False


def test_source_registry_reload_when_failed(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """読み込みが例外で止まっても待ちを解く（異常系）。"""

    # 準備
    def failing_load(
        entry: SourceEntry,
        *,
        index: int,
        lookup: object = None,
        unit: object = None,
        exclusion_check: object,
    ) -> LoadResult:
        msg = "読めない"
        raise RuntimeError(msg)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", failing_load)
    terminal = make_terminal_config(
        sources=[make_entry("/tmp/a/project-index.yaml", source_id="a")]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    errors: list[BaseException] = []

    def reload_in_thread() -> None:
        try:
            registry.reload(terminal)
        except RuntimeError as error:
            errors.append(error)

    async def scenario() -> None:
        waiter = asyncio.ensure_future(registry.wait_loaded())
        await asyncio.sleep(0)
        await asyncio.to_thread(reload_in_thread)
        await asyncio.wait_for(waiter, timeout=10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert [str(error) for error in errors] == ["読めない"]
    assert registry.loading is False
    assert registry.served() == []


class _Loader:
    """名前ごとに結果を返し、読んだ順を記録し、指定した名前で止まる配信元の読み込みの偽物。"""

    def __init__(
        self,
        make_served_source: Callable[..., ServedSource],
        make_status: Callable[..., SourceStatus],
        *,
        blocked: tuple[str, ...] = (),
        failing: tuple[str, ...] = (),
        names: dict[str, str] | None = None,
    ) -> None:
        self.order: list[str] = []
        self.lookups: list[SchemaRefLookup] = []
        self.entered = {name: threading.Event() for name in blocked}
        self.release = {name: threading.Event() for name in blocked}
        self._failing = failing
        self._names = names or {}
        self._make_served_source = make_served_source
        self._make_status = make_status

    def __call__(
        self,
        entry: SourceEntry,
        *,
        index: int,
        lookup: SchemaRefLookup,
        unit: Callable[[], AbstractContextManager[None]] | None = None,
        exclusion_check: object,
    ) -> LoadResult:
        # 設定のパス `/tmp/{名前}/project-index.yaml` から名前を取る
        name = Path(entry.config[0]).parent.name
        self.order.append(name)
        self.lookups.append(lookup)
        if name in self.entered:
            self.entered[name].set()
            self.release[name].wait(timeout=10)
        if name in self._failing:
            msg = f"{name} を読めない"
            raise RuntimeError(msg)
        source_id = entry.id or self._names.get(name, name)
        return (
            self._make_served_source(id=source_id, root=Path("/tmp") / name),
            self._make_status(source_id, index),
        )


def _entries(
    make_entry: Callable[..., SourceEntry], *names: str, with_id: bool = True
) -> list[SourceEntry]:
    """名前ごとに `/tmp/{名前}/project-index.yaml` を読む行を作る。"""
    return [
        make_entry(f"/tmp/{name}/project-index.yaml", source_id=name if with_id else None)
        for name in names
    ]


def test_source_registry_load(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行ごとに読み込み、全ての行を読み込むと読み込み中が終わる（正常系）。"""
    # 準備
    results: list[LoadResult] = [
        (make_served_source(id="a"), make_status("a", 0)),
        (make_served_source(id="b"), make_status("b", 1)),
        (None, make_status("c", 2, "disabled")),
    ]

    def fake_load(
        entry: object, *, index: int, lookup: object, unit: object = None, exclusion_check: object
    ) -> object:
        return results[index]

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", fake_load)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b", "c"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    # 実行
    registry.load(terminal)
    # 検証
    assert registry.loading is False
    assert [(status.id, status.status) for status in registry.statuses()] == [
        ("a", "serving"),
        ("b", "serving"),
        ("c", "disabled"),
    ]
    assert len(registry.served()) == 2


def test_source_registry_load_when_schema_ref(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行ごとの読み込みに、端末の設定から作ったほかの配信元の引き当てを渡す（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    # 実行
    registry.load(terminal)
    # 検証
    assert len(loader.lookups) == 2
    assert loader.lookups[0] is loader.lookups[1]
    assert loader.lookups[0]("b") == Path("/tmp/b/project-index.yaml")
    assert loader.lookups[0]("missing") is None


def test_source_registry_load_when_lookup_failed(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """引き当ての作成が例外で止まっても、待ちを解いて読み込み中を終える（異常系）。"""
    # 準備

    def failing_lookup(terminal: TerminalConfig) -> SchemaRefLookup:
        msg = "引き当てを作れない"
        raise RuntimeError(msg)

    monkeypatch.setattr(registry_module, "terminal_lookup", failing_lookup)
    terminal = make_terminal_config(sources=_entries(make_entry, "a"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    errors: list[BaseException] = []

    def work() -> None:
        try:
            registry.load(terminal)
        except RuntimeError as error:
            errors.append(error)

    async def scenario() -> None:
        waiter = asyncio.ensure_future(registry.wait_loaded())
        worker = threading.Thread(target=work)
        worker.start()
        await asyncio.wait_for(waiter, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert registry.loading is False
    assert [str(error) for error in errors] == ["引き当てを作れない"]


def test_source_registry_load_when_row_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """読み込んだ行は、他の行の読み込み中でも引ける（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("b",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    loader.entered["b"].wait(timeout=10)
    # 実行
    result = registry.get("a")
    loading = registry.loading
    loader.release["b"].set()
    worker.join(timeout=10)
    # 検証
    assert result.id == "a"
    assert loading is True


def test_source_registry_load_when_slow_row(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """読み込みの遅い行がほかの行の読み込みを止めない（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("slow",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "slow", "a"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    loader.entered["slow"].wait(timeout=10)
    # 実行
    a_done = registry._row_waiters._rows_done[1].wait(timeout=10)
    result = registry.get("a")
    loading = registry.loading
    loader.release["slow"].set()
    worker.join(timeout=10)
    # 検証
    assert a_done is True
    assert result.id == "a"
    assert loading is True
    assert [source.id for source in registry.served()] == ["slow", "a"]


def test_source_registry_statuses_with_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """読み込み中の行を loading で並べる（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("b",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    entries = [
        make_entry("/tmp/a/project-index.yaml", source_id="a"),
        make_entry("/tmp/b/project-index.yaml", source_id=None),
    ]
    terminal = make_terminal_config(sources=entries)
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    loader.entered["b"].wait(timeout=10)
    registry._row_waiters._rows_done[0].wait(timeout=10)
    # 実行
    result = registry.statuses_with_loading()
    statuses = registry.statuses()
    loader.release["b"].set()
    worker.join(timeout=10)
    # 検証
    assert [(status.id, status.index, status.status) for status in result] == [
        ("a", 0, "serving"),
        ("sources[1]", 1, "loading"),
    ]
    assert result[1].config == tuple(entries[1].config)
    assert [status.id for status in statuses] == ["a"]


def test_source_registry_load_when_requested(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """待っている要求が指す行を先に読み込む（正常系）。"""
    # 準備
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    loader = _Loader(make_served_source, make_status, blocked=("a", "b"))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b", "c"))
    waiting = threading.Event()
    registry = SourceRegistry(
        loading=True, on_waiting=waiting.set, exclusion_check=search_exclude_violations
    )
    observed: dict[str, object] = {}

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["a"].wait, 10)
        waiter = asyncio.ensure_future(registry.wait_for(ids=["c"]))
        await asyncio.to_thread(waiting.wait, 10)
        loader.release["a"].set()
        await asyncio.wait_for(waiter, timeout=10)
        # b は止めてあるので、待ちが済んだ時点で b の読み込みは終わっていない
        observed["b_loaded_when_done"] = registry.loading is False
        loader.release["b"].set()
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert loader.order == ["a", "c", "b"]
    assert observed["b_loaded_when_done"] is False


def test_source_registry_load_when_row_failed(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行の読み込みが例外で止まっても、その行を配信せずに残りの行を読み込む（異常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, failing=("broken",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "broken", "sample"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)

    async def scenario() -> None:
        waiter = asyncio.ensure_future(registry.wait_for(ids=["broken"]))
        await asyncio.sleep(0)
        await asyncio.to_thread(registry.load, terminal)
        await asyncio.wait_for(waiter, timeout=10)

    # 実行
    asyncio.run(scenario())
    # 検証
    with pytest.raises(SourceNotServedError) as exc_info:
        registry.get("broken")
    assert [error.path for error in exc_info.value.violations] == ["sources[0]"]
    assert registry.get("sample").id == "sample"
    assert registry.loading is False


def test_source_registry_load_when_duplicate_loaded_later(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """後の行が先に読み込まれて ID が重なる（正常系）。"""
    # 準備
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    from project_index.features.settings.types import SourceScope

    loader = _Loader(make_served_source, make_status, blocked=("z",), names={"x": "a", "y": "a"})
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(
        sources=[
            make_entry("/tmp/z/project-index.yaml", source_id="z"),
            make_entry("/tmp/x/project-index.yaml", scope=SourceScope(read=["/w/x/**"])),
            make_entry("/tmp/y/project-index.yaml", scope=SourceScope(read=["/w/y/**"])),
        ]
    )
    waiting = threading.Event()
    registry = SourceRegistry(
        loading=True, on_waiting=waiting.set, exclusion_check=search_exclude_violations
    )

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["z"].wait, 10)
        waiter = asyncio.ensure_future(registry.wait_for(cwd="/w/y/q"))
        await asyncio.to_thread(waiting.wait, 10)
        loader.release["z"].set()
        await asyncio.wait_for(waiter, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert loader.order == ["z", "y", "x"]
    statuses = registry.statuses()
    assert [status.status for status in statuses] == ["serving", "serving", "not_served"]
    assert [error.path for error in statuses[2].errors] == ["sources[2].id"]
    assert registry.get("a").root == Path("/tmp/x")


def test_source_registry_load_when_duplicate_loaded_later_with_on_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """後の行が先に読み込まれて ID が重なると、入れ替えた後の処理を呼ぶ（正常系）。"""
    # 準備
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    from project_index.features.settings.types import SourceScope

    loader = _Loader(make_served_source, make_status, blocked=("z",), names={"x": "a", "y": "a"})
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(
        sources=[
            make_entry("/tmp/z/project-index.yaml", source_id="z"),
            make_entry("/tmp/x/project-index.yaml", scope=SourceScope(read=["/w/x/**"])),
            make_entry("/tmp/y/project-index.yaml", scope=SourceScope(read=["/w/y/**"])),
        ]
    )
    waiting = threading.Event()
    rebuilt: list[ServedSource] = []
    registry = SourceRegistry(
        on_rebuilt=rebuilt.append,
        loading=True,
        on_waiting=waiting.set,
        exclusion_check=search_exclude_violations,
    )

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["z"].wait, 10)
        waiter = asyncio.ensure_future(registry.wait_for(cwd="/w/y/q"))
        await asyncio.to_thread(waiting.wait, 10)
        loader.release["z"].set()
        await asyncio.wait_for(waiter, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert loader.order == ["z", "y", "x"]
    assert [(source.id, source.root) for source in rebuilt] == [("a", Path("/tmp/x"))]


def test_source_registry_load_when_duplicate_loaded_earlier_with_on_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """先の行が先に読み込まれて ID が重なると、入れ替えた後の処理を呼ばない（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, names={"x": "a", "y": "a"})
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "x", "y", with_id=False))
    rebuilt: list[ServedSource] = []
    registry = SourceRegistry(
        on_rebuilt=rebuilt.append, loading=True, exclusion_check=search_exclude_violations
    )
    # 実行
    registry.load(terminal)
    # 検証
    assert loader.order == ["x", "y"]
    assert rebuilt == []
    statuses = registry.statuses()
    assert [status.status for status in statuses] == ["serving", "not_served"]
    assert [error.path for error in statuses[1].errors] == ["sources[1].id"]


def test_source_registry_wait_for(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """指す行の読み込みだけを待つ（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("b",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    observed: dict[str, object] = {}

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["b"].wait, 10)
        await asyncio.wait_for(registry.wait_for(ids=["a"]), timeout=10)
        waiter_b = asyncio.ensure_future(registry.wait_for(ids=["b"]))
        await asyncio.sleep(0.05)
        observed["b_before"] = waiter_b.done()
        loader.release["b"].set()
        await asyncio.wait_for(waiter_b, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert observed["b_before"] is False


def test_source_registry_wait_for_when_cwd(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """作業場所が scope に当たる行を待つ（正常系）。"""
    # 準備
    from project_index.features.settings.types import SourceScope

    loader = _Loader(make_served_source, make_status, blocked=("b",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(
        sources=[
            make_entry(
                "/tmp/a/project-index.yaml", source_id="a", scope=SourceScope(read=["/w/a/**"])
            ),
            make_entry(
                "/tmp/b/project-index.yaml", source_id="b", scope=SourceScope(read=["/w/b/**"])
            ),
        ]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    observed: dict[str, object] = {}

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["b"].wait, 10)
        await asyncio.wait_for(registry.wait_for(cwd="/w/a/x"), timeout=10)
        waiter_c = asyncio.ensure_future(registry.wait_for(cwd="/w/c"))
        await asyncio.sleep(0.05)
        observed["c_before"] = waiter_c.done()
        loader.release["b"].set()
        await asyncio.wait_for(waiter_c, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert observed["c_before"] is False


def test_source_registry_wait_for_when_id_less_row(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """ID を持たない行は、ID で指す要求でも待つ（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("m",), names={"m": "n"})
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(
        sources=[
            make_entry("/tmp/a/project-index.yaml", source_id="a"),
            make_entry("/tmp/m/project-index.yaml"),
        ]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    observed: dict[str, object] = {}

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["m"].wait, 10)
        waiter = asyncio.ensure_future(registry.wait_for(ids=["n"]))
        await asyncio.sleep(0.05)
        observed["before"] = waiter.done()
        loader.release["m"].set()
        await asyncio.wait_for(waiter, timeout=10)
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert observed["before"] is False
    assert registry.get("n").id == "n"


def test_source_registry_wait_for_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """取り消された待ちを外す（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status, blocked=("b",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    observed: dict[str, object] = {}

    async def scenario() -> None:
        worker = threading.Thread(target=registry.load, args=(terminal,))
        worker.start()
        await asyncio.to_thread(loader.entered["b"].wait, 10)
        task = asyncio.ensure_future(registry.wait_for(ids=["b"]))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            observed["cancelled"] = True
        observed["waiters"] = list(registry._row_waiters._waiters)
        loader.release["b"].set()
        await asyncio.to_thread(worker.join, 10)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert observed["cancelled"] is True
    assert observed["waiters"] == []


def test_source_registry_get_when_row_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """読み込んでいない行の ID を引くと、その行の読み込みを待つ（正常系）。"""
    # 準備
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    loader = _Loader(make_served_source, make_status, blocked=("a",))
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "b"))
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    loader.entered["a"].wait(timeout=10)
    results: list[ServedSource] = []
    getter = threading.Thread(target=lambda: results.append(registry.get("b")))
    getter.start()
    getter.join(timeout=0.2)
    # 実行
    returned_before = bool(results)
    loader.release["a"].set()
    getter.join(timeout=10)
    worker.join(timeout=10)
    # 検証
    assert returned_before is False
    assert [source.id for source in results] == ["b"]
    assert loader.order == ["a", "b"]


def test_source_registry_reload_changed(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """変わった行だけを読み込む（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a", "b")))
    before = registry.get("a")
    changed = [
        make_entry("/tmp/a/project-index.yaml", source_id="a"),
        make_entry("/tmp/b/project-index.yaml", source_id="b", outside_read=False),
    ]
    loader.order.clear()
    # 実行
    statuses = registry.reload_changed(make_terminal_config(sources=changed))
    # 検証
    assert loader.order == ["b"]
    assert registry.get("a") is before
    assert [(status.id, status.index) for status in statuses] == [("a", 0), ("b", 1)]


def test_source_registry_reload_changed_when_added(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """追加した行だけを読み込む（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    loader.order.clear()
    # 実行
    registry.reload_changed(make_terminal_config(sources=_entries(make_entry, "a", "c")))
    # 検証
    assert loader.order == ["c"]
    assert sorted(source.id for source in registry.served()) == ["a", "c"]


def test_source_registry_reload_changed_when_deleted(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """削除した行の配信元を除き、後ろの行の位置を詰める（正常系）。"""
    # 準備
    loader = _Loader(make_served_source, make_status)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", loader)
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a", "b", "c")))
    loader.order.clear()
    # 実行
    statuses = registry.reload_changed(make_terminal_config(sources=_entries(make_entry, "a", "c")))
    # 検証
    assert loader.order == []
    with pytest.raises(UnknownSourceError):
        registry.get("b")
    assert [(status.id, status.index) for status in statuses] == [("a", 0), ("c", 1)]


def test_source_registry_reload_changed_when_not_served(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """配信していなかった行は値が同じでも再読み込みする（正常系）。"""
    # 準備
    order: list[str] = []
    results: dict[str, LoadResult] = {
        "a": (make_served_source(id="a"), make_status("a", 0)),
        "broken": (None, make_status("broken", 1, "not_served")),
    }

    def fake_load(
        entry: SourceEntry, *, index: int, lookup: SchemaRefLookup, exclusion_check: object
    ) -> LoadResult:
        order.append(str(entry.id))
        return results[str(entry.id)]

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", fake_load)
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    terminal = make_terminal_config(sources=_entries(make_entry, "a", "broken"))
    registry.reload(terminal)
    order.clear()
    # 実行
    registry.reload_changed(terminal)
    # 検証
    assert order == ["broken"]


class _UnitLoader:
    """受け取った `unit` に 2 回入り、入るたびに関所の 1 件の中かを行の名前ごとに記録する配信元の読み込みの偽物。"""

    def __init__(
        self,
        gate: BackgroundGate,
        make_served_source: Callable[..., ServedSource],
        make_status: Callable[..., SourceStatus],
        *,
        hold: dict[str, threading.Event] | None = None,
        together: threading.Barrier | None = None,
    ) -> None:
        self.inside: dict[str, list[bool]] = {}
        self._gate = gate
        self._hold = hold or {}
        self.started = {name: threading.Event() for name in self._hold}
        self._together = together
        self._make_served_source = make_served_source
        self._make_status = make_status

    def __call__(
        self,
        entry: SourceEntry,
        *,
        index: int,
        lookup: SchemaRefLookup,
        unit: Callable[[], AbstractContextManager[None]] | None = None,
        exclusion_check: object,
    ) -> LoadResult:
        name = Path(entry.config[0]).parent.name
        if name in self._hold:
            self.started[name].set()
            self._hold[name].wait(timeout=10)
        assert unit is not None
        records = self.inside.setdefault(name, [])
        for _ in range(2):
            with unit():
                records.append(self._gate.in_unit)
                if self._together is not None:
                    self._together.wait()
        return (
            self._make_served_source(id=name, root=Path("/tmp") / name),
            self._make_status(name, index),
        )


def test_source_registry_load_when_gated(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """要求が待っていない行だけを関所で休ませる（正常系）。"""
    # 準備
    slept: list[float] = []
    gate = BackgroundGate(sleep=slept.append)
    waiting = threading.Event()
    gated_loader = _UnitLoader(gate, make_served_source, make_status, hold={"a": waiting})
    registry = SourceRegistry(
        loading=True, on_waiting=waiting.set, gate=gate, exclusion_check=search_exclude_violations
    )
    idle_slept: list[float] = []
    idle_gate = BackgroundGate(sleep=idle_slept.append)
    idle_loader = _UnitLoader(
        idle_gate, make_served_source, make_status, together=threading.Barrier(2, timeout=10)
    )
    idle_registry = SourceRegistry(
        loading=True, gate=idle_gate, exclusion_check=search_exclude_violations
    )

    async def scenario() -> None:
        worker = threading.Thread(
            target=registry.load,
            args=(make_terminal_config(sources=_entries(make_entry, "a", "b")),),
        )
        worker.start()
        await asyncio.to_thread(gated_loader.started["a"].wait, 10)
        await registry.wait_for(ids=["a"])
        await asyncio.to_thread(worker.join, 10)

    # 実行
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", gated_loader)
    with gate.foreground():
        asyncio.run(scenario())
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 2)
    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", idle_loader)
    idle_registry.load(make_terminal_config(sources=_entries(make_entry, "b", "c")))
    # 検証
    assert gated_loader.inside == {"a": [False, False], "b": [True, True]}
    assert len(slept) == 2
    assert [status.status for status in idle_registry.statuses()] == ["serving", "serving"]
    assert sorted(idle_loader.inside) == ["b", "c"]
    assert idle_slept == []


def test_source_registry_docs_served(
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """組み込みの配信元を末尾に加える（正常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    source = make_served_source(id="a")
    builtin = make_served_source(id="project-index", builtin=True, scope_write=[])
    registry._snapshot = ({"a": source}, [make_status("a", 0)])
    registry._builtin = builtin
    # 実行
    result = registry.docs_served()
    # 検証
    assert [item.id for item in result] == ["a", "project-index"]
    assert [item.id for item in registry.served()] == ["a"]


def test_source_registry_get_for_docs(
    make_served_source: Callable[..., ServedSource],
) -> None:
    """組み込みの配信元を参照する（正常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    builtin = make_served_source(id="project-index", builtin=True, scope_write=[])
    registry._builtin = builtin
    # 実行
    result = registry.get_for_docs("project-index")
    # 検証
    assert result is builtin
    with pytest.raises(UnknownSourceError):
        registry.get("project-index")


def test_source_registry_get_for_docs_when_row(
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行の配信元は get と同じ（正常系）。"""
    # 準備
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    source = make_served_source(id="a")
    registry._snapshot = ({"a": source}, [make_status("a", 0)])
    # 実行
    result = registry.get_for_docs("a")
    # 検証
    assert result is source


def test_source_registry_load_when_builtin(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """読み込みで組み込みの配信元を作る（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(
        clone,
        {
            "project-index.yaml": (
                'version: "3"\n'
                "name: project-index\n"
                "documents:\n"
                "  - id: guide\n"
                "    paths: [docs/guide/*/*.yaml]\n"
                "    schema: schemas/guide.schema.yaml\n"
                "  - id: agent_flow\n"
                "    paths: [docs/agent-flow/*.yaml]\n"
                "    schema: schemas/agent_flow.schema.yaml\n"
                "  - id: flowchart\n"
                "    paths: [docs/flowchart/*.yaml]\n"
                "    schema: schemas/flowchart.schema.yaml\n"
            ),
            "schemas/builtin-document.schema.yaml": (
                "type: object\nrequired: [id]\nproperties:\n  id: {type: string}\n"
            ),
            "docs/guide/導入/guide-a.yaml": "id: guide-a\n",
            "docs/agent-flow/flow-a.yaml": "id: flow-a\n",
            "docs/flowchart/flowchart-a.yaml": "id: flowchart-a\n",
        },
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    terminal = make_terminal_config(clone=clone, sources=[])
    registered = make_terminal_config(
        clone=clone,
        sources=[make_entry(str(clone / "project-index.yaml"), source_id="project-index")],
    )
    # 実行
    registry.load(terminal)
    loaded = registry.docs_served()
    served_after_load = registry.served()
    registry.reload(registered)
    # 検証
    assert [(item.id, item.builtin) for item in loaded] == [("project-index", True)]
    assert served_after_load == []
    assert registry._builtin is None


RETRY_REASON = "sources[0]: 一時的な理由で読み込みに失敗しました。自動で再試行します"
# 裏の再試行を待つ上限の秒数
RETRY_WAIT_SEC = 10


class _RetryLoader:
    """行の ID ごとに決めた結果を順に返却し（最後の結果を繰り返す）、読んだ ID を記録する配信元の読み込みの偽物。"""

    def __init__(self, results: dict[str, list[LoadResult]]) -> None:
        self.order: list[str] = []
        self.times: list[float] = []
        # 値があれば、この回数目の読み込みを `resume` まで止める
        self.hold_at: int | None = None
        self.started = threading.Event()
        self.resume = threading.Event()
        self.finished = threading.Event()
        self._results = results

    def __call__(self, entry: SourceEntry, *, index: int, **_kwargs: object) -> LoadResult:
        source_id = str(entry.id)
        self.order.append(source_id)
        self.times.append(time.monotonic())
        if len(self.order) == self.hold_at:
            self.started.set()
            self.resume.wait(timeout=RETRY_WAIT_SEC)
            self.finished.set()
        results = self._results[source_id]
        served, status = results.pop(0) if len(results) > 1 else results[0]
        return served, dataclasses.replace(status, index=index)


def _wait_until(predicate: Callable[[], bool]) -> None:
    """条件が成り立つまで待つ。"""
    limit = time.monotonic() + RETRY_WAIT_SEC
    while not predicate():
        assert time.monotonic() < limit
        time.sleep(0.005)


@pytest.fixture
def retry_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[Callable[..., SourceRegistry]]:
    """配信元の読み込みの偽物と再試行の間隔を差し替えた一覧を作る関数を返し、テストの後に再試行を終える。"""
    created: list[SourceRegistry] = []

    def _make(
        loader: _RetryLoader,
        *,
        interval: float = 0.02,
        loading: bool = False,
        on_rebuilt: Callable[[ServedSource], None] | None = None,
    ) -> SourceRegistry:
        monkeypatch.setattr(retry_queue_module, "RETRY_FIRST_SEC", interval)
        for module in (registry_module, reload_rows_module):
            monkeypatch.setattr(module, "load_source", loader)
        registry = SourceRegistry(
            on_rebuilt=on_rebuilt, loading=loading, exclusion_check=search_exclude_violations
        )
        created.append(registry)
        return registry

    yield _make
    for registry in created:
        registry.stop_retries()


def test_source_registry_reload_when_temporary(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """一時的に失敗した行は前の設定で配信を続ける（正常系）。"""
    # 準備
    first = make_served_source(id="a")
    loader = _RetryLoader(
        {
            "a": [
                (first, make_status("a", 0)),
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
            ]
        }
    )
    registry = retry_registry(loader, interval=60)
    terminal = make_terminal_config(sources=_entries(make_entry, "a"))
    registry.reload(terminal)
    # 実行
    [status] = registry.reload(terminal)
    # 検証
    assert (status.status, status.retry_reason) == ("serving", RETRY_REASON)
    assert registry.served() == [first]


def test_source_registry_get_when_default_ref_moved_temporary(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_status: Callable[..., SourceStatus],
) -> None:
    """組み立て直しの一時的な失敗で前の設定を維持し、要求を待たせない（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    terminal = make_terminal_config(
        sources=[make_entry(str(root / "project-index.yaml"), source_id="a")]
    )
    monkeypatch.setattr(retry_queue_module, "RETRY_FIRST_SEC", 60)
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    [before] = registry.served()
    commit_all(root, {"docs/rule/doc-3.yaml": "id: doc-3\nname: 文書 3\n"})
    loader = _RetryLoader(
        {"a": [(None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON))]}
    )
    monkeypatch.setattr(registry_module, "load_source", loader)
    # 実行
    results = [registry.get("a"), registry.get("a"), registry.get("a")]
    registry.stop_retries()
    # 検証
    assert [source is before for source in results] == [True, True, True]
    assert loader.order == ["a"]
    [status] = registry.statuses()
    assert (status.status, status.retry_reason) == ("serving", RETRY_REASON)


def test_source_registry_get_when_default_ref_moved_violation(
    retry_registry: Callable[..., SourceRegistry],
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """組み立て直しが設定の違反になったら、待っていた要求にも古い配信元を返却しない（異常系）。"""
    # 準備
    broken = Violation(path="documents[0].paths", rule="必須のキーが無い")
    loader = _RetryLoader(
        {
            "a": [
                (make_served_source(id="a", config_commit="old"), make_status("a", 0)),
                (None, make_status("a", 0, "not_served", errors=[broken])),
            ]
        }
    )
    registry = retry_registry(loader)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    # 2 つの要求が commit の違いを確認してから、組み立て直しのロックへ進む
    confirmed = threading.Barrier(2)

    def moved_commit(_source: ServedSource) -> str:
        confirmed.wait(timeout=RETRY_WAIT_SEC)
        return "new"

    monkeypatch.setattr(registry_module, "current_commit", moved_commit)
    # 実行
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(registry.get, "a") for _ in range(2)]
        errors = [future.exception() for future in futures]
    # 検証
    assert [type(error) for error in errors] == [SourceNotServedError, SourceNotServedError]
    assert loader.order == ["a", "a"]


def test_source_registry_reload_changed_when_retrying(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """再試行中の行も再度読み込む（正常系）。"""
    # 準備
    loader = _RetryLoader(
        {
            "a": [(make_served_source(id="a"), make_status("a", 0, retry_reason=RETRY_REASON))],
            "b": [(make_served_source(id="b"), make_status("b", 1))],
            "c": [(make_served_source(id="c"), make_status("c", 2))],
        }
    )
    registry = retry_registry(loader, interval=60)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a", "b")))
    loader.order.clear()
    # 実行
    registry.reload_changed(make_terminal_config(sources=_entries(make_entry, "a", "b", "c")))
    # 検証
    assert loader.order == ["a", "c"]


def test_source_registry_reload_changed_when_changed_row_temporary(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """値が変わった行は前の設定を維持しない（正常系）。"""
    # 準備
    loader = _RetryLoader(
        {
            "a": [
                (make_served_source(id="a"), make_status("a", 0)),
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
            ]
        }
    )
    registry = retry_registry(loader, interval=60)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    changed = make_entry("/tmp/a/project-index.yaml", source_id="a", scope={"read": ["/x/**"]})
    # 実行
    [status] = registry.reload_changed(make_terminal_config(sources=[changed]))
    # 検証
    assert (status.status, status.retry_reason) == ("not_served", RETRY_REASON)
    assert registry.served() == []


def test_source_registry_retry_row(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """一時的に失敗した行を配信に戻す（正常系）。"""
    # 準備
    recovered = make_served_source(id="a")
    loader = _RetryLoader(
        {
            "a": [
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
                (recovered, make_status("a", 0)),
            ],
            "b": [(make_served_source(id="b"), make_status("b", 1))],
        }
    )
    rebuilt: list[ServedSource] = []
    registry = retry_registry(loader, loading=True, on_rebuilt=rebuilt.append)
    # 実行
    registry.load(make_terminal_config(sources=_entries(make_entry, "a", "b")))
    loading = registry.loading
    _wait_until(lambda: bool(rebuilt))
    # 検証
    assert loading is False
    assert [source.id for source in registry.served()] == ["a", "b"]
    assert [status.retry_reason for status in registry.statuses()] == [None, None]
    assert rebuilt == [recovered]


def test_source_registry_retry_row_when_violation(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_status: Callable[..., SourceStatus],
) -> None:
    """設定の違反になったら再試行を中止する（正常系）。"""
    # 準備
    broken = Violation(path="documents[0].paths", rule="必須のキーが無い")
    loader = _RetryLoader(
        {
            "a": [
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
                (None, make_status("a", 0, "not_served", errors=[broken])),
            ]
        }
    )
    registry = retry_registry(loader)
    # 実行
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    _wait_until(lambda: registry.statuses()[0].errors == [broken])
    time.sleep(0.1)
    # 検証
    [status] = registry.statuses()
    assert (status.status, status.retry_reason) == ("not_served", None)
    assert loader.order == ["a", "a"]


def test_source_registry_retry_row_when_partial(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行のみに及ぶ失敗でも配信を始め、再試行を続ける（正常系）。"""
    # 準備
    excluded = (ExcludedRow(index=1, kind="specs", errors=("documents[1].schema: NG",)),)
    loader = _RetryLoader(
        {
            "a": [
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
                (
                    make_served_source(id="a"),
                    make_status("a", 0, excluded_rows=excluded, retry_reason=RETRY_REASON),
                ),
                (make_served_source(id="a"), make_status("a", 0)),
            ]
        }
    )
    loader.hold_at = 3
    registry = retry_registry(loader)
    # 実行
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    assert loader.started.wait(timeout=RETRY_WAIT_SEC)
    [partial] = registry.statuses()
    loader.resume.set()
    _wait_until(lambda: registry.statuses()[0].retry_reason is None)
    # 検証
    assert (partial.status, partial.excluded_rows) == ("serving", excluded)
    assert registry.statuses()[0].excluded_rows == ()


def test_source_registry_retry_row_when_changed(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """読み込みの間に行が変わった場合は結果を破棄する（正常系）。"""
    # 準備
    loader = _RetryLoader(
        {
            "a": [
                (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON)),
                (make_served_source(id="a"), make_status("a", 0)),
            ],
            "b": [(make_served_source(id="b"), make_status("b", 1))],
        }
    )
    loader.hold_at = 3
    registry = retry_registry(loader)
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a", "b")))
    assert loader.started.wait(timeout=RETRY_WAIT_SEC)
    # 実行
    registry.reload_changed(make_terminal_config(sources=_entries(make_entry, "b")))
    waited = loader.finished.is_set()
    loader.resume.set()
    time.sleep(0.1)
    # 検証
    assert waited is False
    assert [status.id for status in registry.statuses()] == ["b"]
    assert [source.id for source in registry.served()] == ["b"]


def test_source_registry_retry_row_when_temporary_again(
    retry_registry: Callable[..., SourceRegistry],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """再試行が続けて一時的に失敗したら、間隔を延長する（正常系）。"""
    # 準備
    failed: LoadResult = (None, make_status("a", 0, "not_served", retry_reason=RETRY_REASON))
    loader = _RetryLoader(
        {"a": [failed, failed, failed, (make_served_source(id="a"), make_status("a", 0))]}
    )
    registry = retry_registry(loader, interval=0.05)
    # 実行
    registry.reload(make_terminal_config(sources=_entries(make_entry, "a")))
    _wait_until(lambda: registry.statuses()[0].status == "serving")
    # 検証（ジッターの下限 0.8 を掛けた間隔より長い）
    assert loader.order == ["a", "a", "a", "a"]
    assert loader.times[1] - loader.times[0] >= 0.04
    assert loader.times[2] - loader.times[1] >= 0.08
    assert loader.times[3] - loader.times[2] >= 0.16
