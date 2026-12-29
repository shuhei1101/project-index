from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from typing import TYPE_CHECKING, cast

from project_index.features.describe import source_checks as source_checks_module
from project_index.features.documents.sync import check_sync
from project_index.features.history.snapshot import SnapshotStore
from project_index.server.mcp import docs_tools as docs_tools_module
from project_index.shared.narrowing import as_yaml_list
from tests.conftest import contents, dig, objects, strings
from tests.integration.server.conftest import NO_RETRY_SEC, shared_ref_files

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import SyncReport
    from project_index.features.sources.types import ServedSource
    from tests.integration.server.conftest import (
        LoadingServerEnv,
        ServerEnv,
        SourceSpec,
        TimeOutGit,
    )

LOADING_LINE = (
    "配信元: 読み込み中（読み込みが終わっていない配信元を指す文書の MCP の呼び出しは待たされます）"
)
# 検査を止めた合図を待つ上限
CHECK_WAIT_SEC = 30
CHECKING_LINE = "検査: 検査中（索引の同期の件数は検査が済んだ後に出ます）"
EXPORTING_LINE = (
    "リビジョンの書き出し: 書き出し中（書き出し中のリビジョンを読む要求は待たされます）"
)
# 裏のリビジョンの書き出しのスレッドの名前
EXPORT_THREAD = "project-index-revision-export"
BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
) -> None:
    """配信中・配信していない配信元の状態を返す（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_file_set(1))
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    env = make_server(sample, broken)
    env.wait_background()
    # 実行
    markdown = env.call_admin("status")
    result = env.call_admin("status", format="json")
    # 検証
    sources = {dig(item, "id"): item for item in as_yaml_list(dig(result.data, "sources"))}
    assert not markdown.is_error
    assert result.data["version"] == version("project-index")
    assert dig(sources, "sample", "status") == "serving"
    assert dig(sources, "sample", "sync", "unindexed_files") == 1
    assert dig(sources, "sample", "sync", "unresolved_related") == 0
    assert dig(sources, "broken", "status") == "not_served"
    assert any("documents[0].paths" in error for error in strings(dig(sources, "broken", "errors")))
    assert result.structured == json.loads(result.text)
    assert "| sample | serving |" in markdown.text


def test_normal_when_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """配信元の読み込みを待たずに、読み込み中であることを返す（正常系）。"""
    # 準備
    loading = make_loading_server(make_source("sample"))
    env = loading.env
    # 実行
    before = env.call_admin("status", format="json")
    markdown = env.call_admin("status")
    loading.finish()
    after = env.call_admin("status", format="json")
    # 検証
    assert before.data["loading"] is True
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(dig(before.data, "sources"))
    ] == [("sample", "loading")]
    assert LOADING_LINE in markdown.text
    assert after.data["loading"] is False
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(dig(after.data, "sources"))
    ] == [("sample", "serving")]


def test_normal_when_checking(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """検査が済んでいない配信元は、同期の件数を持たずに返す（正常系）。"""
    # 準備
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocked_check(store: DocumentStore, source: ServedSource) -> SyncReport:
        calls.append(source.id)
        entered.set()
        release.wait(timeout=CHECK_WAIT_SEC)
        return check_sync(store, source)

    monkeypatch.setattr(source_checks_module, "check_sync", blocked_check)
    loading = make_loading_server(make_source("sample", sample_sync_file_set(1)), blocked=())
    env = loading.env
    # 実行
    reached = entered.wait(timeout=CHECK_WAIT_SEC)
    before = env.call_admin("status", format="json")
    markdown = env.call_admin("status")
    release.set()
    loading.thread.join(timeout=CHECK_WAIT_SEC)
    env.wait_background()
    after = env.call_admin("status", format="json")
    # 検証
    [source_before] = objects(dig(before.data, "sources"))
    [source_after] = as_yaml_list(dig(after.data, "sources"))
    assert reached
    assert before.data["loading"] is False
    assert before.data["checking"] is True
    assert after.data["checking"] is False
    assert dig(source_before, "status") == "serving"
    # 空の値は MCP の結果から落ちる
    assert source_before.get("sync") is None
    assert "| sample | serving |" in markdown.text
    assert "検査中" in markdown.text
    assert dig(source_after, "sync", "unindexed_files") == 1
    assert calls == ["sample"]


def test_normal_when_reload_checking(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`reload` の後の裏の検査が済むまで、検査の最中であることを返す（正常系）。"""
    # 準備
    release = threading.Event()
    calls: list[str] = []

    def blocked_check(store: DocumentStore, source: ServedSource) -> SyncReport:
        calls.append(source.id)
        # 起動の後の 1 回はそのまま通し、再読み込みの後の検査は合図まで止める
        if len(calls) > 1:
            release.wait(timeout=CHECK_WAIT_SEC)
        return check_sync(store, source)

    monkeypatch.setattr(source_checks_module, "check_sync", blocked_check)
    env = make_server(make_source("sample", sample_sync_file_set(1), git=False))
    env.wait_background()
    # 実行
    reloaded = env.call_admin("reload", format="json")
    before = env.call_admin("status", format="json")
    markdown = env.call_admin("status")
    release.set()
    env.wait_background()
    after = env.call_admin("status", format="json")
    # 検証
    [source_before] = objects(dig(before.data, "sources"))
    [source_after] = as_yaml_list(dig(after.data, "sources"))
    assert not reloaded.is_error
    assert before.data["checking"] is True
    assert dig(source_before, "status") == "serving"
    # 空の値は MCP の結果から落ちる
    assert source_before.get("sync") is None
    assert CHECKING_LINE in markdown.text
    assert after.data["checking"] is False
    assert dig(source_after, "sync", "unindexed_files") == 1


def test_normal_when_exporting(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """裏のリビジョンの書き出しが済むまで、書き出しの最中であることを返す（正常系）。"""
    # 準備
    release = threading.Event()
    original = SnapshotStore.checkout

    def blocked_checkout(self: SnapshotStore, repo_root: Path, commit: str) -> Path:
        # 裏の書き出しのスレッドからの呼び出しだけを合図まで止める
        if threading.current_thread().name == EXPORT_THREAD:
            release.wait(timeout=CHECK_WAIT_SEC)
        return original(self, repo_root, commit)

    monkeypatch.setattr(SnapshotStore, "checkout", blocked_checkout)
    env = make_server(make_source("sample"))
    # 実行
    before = env.call_admin("status", format="json")
    markdown = env.call_admin("status")
    release.set()
    env.wait_background()
    after = env.call_admin("status", format="json")
    # 検証
    assert before.data["loading"] is False
    assert before.data["exporting"] is True
    assert EXPORTING_LINE in markdown.text
    assert after.data["exporting"] is False


def test_normal_when_requests_running(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """終わっていない文書の MCP の要求のツール・配信元・状態・経過秒を返却する（正常系）。"""
    # 準備
    sample = make_source("sample")
    env = make_server(sample)
    search = docs_tools_module.search_docs
    entered = threading.Event()
    release = threading.Event()

    def blocked_search(*args: object, **kwargs: object) -> object:
        entered.set()
        release.wait(timeout=CHECK_WAIT_SEC)
        return cast("Callable[..., object]", search)(*args, **kwargs)

    monkeypatch.setattr(docs_tools_module, "search_docs", blocked_search)
    # 実行
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(env.call, "search_docs", source="sample", cwd=str(sample.folder))
        reached = entered.wait(timeout=CHECK_WAIT_SEC)
        before = env.call_admin("status", format="json")
        markdown = env.call_admin("status")
        release.set()
        searched = future.result(timeout=CHECK_WAIT_SEC)
    after = env.call_admin("status", format="json")
    after_markdown = env.call_admin("status")
    # 検証
    assert reached
    [running] = as_yaml_list(dig(before.data, "running"))
    assert dig(running, "tool") == "search_docs"
    assert dig(running, "sources") == ["sample"]
    assert dig(running, "executor") == "docs"
    assert dig(running, "state") == "running"
    assert float(str(dig(running, "seconds"))) >= 0
    assert "実行中の要求:" in markdown.text
    assert "| search_docs | sample | docs | running |" in markdown.text
    assert not searched.is_error
    # 空の値のキーは結果から落とす
    assert "running" not in after.data
    assert "実行中の要求:" not in after_markdown.text


def test_normal_when_document_row_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """行に閉じる違反で除外した行を、配信中の配信元の状態と一緒に返却する（正常系）。"""
    # 準備
    sample = make_source("sample")
    partial = make_source("partial", partial_file_set())
    env = make_server(sample, partial)
    # 実行
    markdown = env.call_admin("status")
    result = env.call_admin("status", format="json")
    # 検証
    states = {dig(state, "id"): state for state in as_yaml_list(dig(result.data, "sources"))}
    assert dig(states, "partial", "status") == "serving"
    excluded = as_yaml_list(dig(states, "partial", "excluded_rows"))
    assert [(dig(row, "index"), dig(row, "kind")) for row in excluded] == [(1, "specs")]
    assert str(dig(excluded, 0, "errors", 0)).startswith("documents[1].schema: ")
    assert "除外した行:" in markdown.text
    assert "| partial | documents[1] | specs | documents[1].schema: " in markdown.text
    assert "excluded_rows" not in contents(dig(states, "sample"))


def test_normal_when_retry_waiting(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    time_out_git: TimeOutGit,
    commit_all: Callable[..., str],
) -> None:
    """一時的に失敗した配信元の状態と一緒に、再試行を待っていることと理由を返却する（正常系）。"""
    # 準備
    stopped = make_source("stopped")
    partial = make_source("partial", shared_ref_files("partial", "specs"))
    stale = make_source("stale")
    sample = make_source("sample")
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    shared = make_source("shared", enabled=False)
    updated: list[Path] = []

    def matches(args: list[str], cwd: Path) -> bool:
        # stale は、default_ref の更新の後の、ファイルの内容の取得のみを時間切れにする
        content = args[0] == "show" and ":" in args[-1]
        return cwd in (stopped.folder, shared.folder) or (cwd in updated and content)

    time_out_git(matches, interval=NO_RETRY_SEC)
    env = make_server(stopped, partial, stale, sample, broken, shared)
    env.wait_background()
    commit_all(stale.folder, {"docs/doc-3.yaml": "id: doc-3\nname: 文書 3\n"})
    updated.append(stale.folder)
    described = env.call("describe", cwd=str(stale.folder), source="stale")
    # 実行
    sources = env.source_statuses()
    markdown = env.call_admin("status")
    # 検証
    assert not described.is_error
    assert sources["stopped"]["status"] == "not_served"
    [error] = strings(sources["stopped"]["errors"])
    reason = str(sources["stopped"]["retry_reason"])
    assert "sources[0]" in error
    assert "git rev-parse --show-toplevel" in error
    assert "timeouts.git_sec を超えたため止めました" in error
    assert "自動で再試行します" in error
    assert "sources[0]" in reason
    assert "git rev-parse --show-toplevel" in reason
    assert "timeouts.git_sec を超えたため止めました" in reason
    assert "自動で再試行します" in reason
    assert sources["partial"]["status"] == "serving"
    [row] = objects(sources["partial"]["excluded_rows"])
    [row_error] = strings(row["errors"])
    row_reason = str(sources["partial"]["retry_reason"])
    assert "documents[1].schema" in row_error
    assert "timeouts.git_sec を超えたため止めました" in row_error
    assert "documents[1].schema" in row_reason
    assert "timeouts.git_sec を超えたため止めました" in row_reason
    assert sources["stale"]["status"] == "serving"
    assert "excluded_rows" not in sources["stale"]
    assert "timeouts.git_sec を超えたため止めました" in str(sources["stale"]["retry_reason"])
    assert "retry_reason" not in sources["sample"]
    assert "retry_reason" not in sources["broken"]
    table = markdown.text.split("再試行中の配信元:")[1].strip().splitlines()[2:]
    assert [line.split(" | ")[0] for line in table] == ["| stopped", "| partial", "| stale"]
