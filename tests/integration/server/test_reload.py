from __future__ import annotations

import dataclasses
import logging
import threading
import time
from typing import TYPE_CHECKING

from project_index.features.describe import source_checks as source_checks_module
from project_index.features.documents.sync import check_sync
from project_index.shared.narrowing import as_yaml_list
from tests.conftest import dig, objects, strings
from tests.integration.server.conftest import wait_for

if TYPE_CHECKING:
    from collections.abc import Callable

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

# 止めた検査の合図を待つ上限
CHECK_WAIT_SEC = 30


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """端末の設定に追加した配信元の配信を始める（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False)
    env = make_server(sample)
    env.rewrite_settings(sample, notes)
    # 実行
    result = env.call_admin("reload", format="json")
    env.wait_background()
    status = env.call_admin("status", format="json")
    # 検証
    found = env.call(
        "search_docs", cwd=str(notes.folder), source="notes", view="ids", format="json"
    )
    described = env.call("describe", cwd=str(sample.folder))
    assert result.data["added"] == ["notes"]
    assert "removed" not in result.data
    assert "not_served" not in result.data
    # 空の値は MCP の結果から落ちる
    assert [
        (dig(item, "id"), item.get("sync")) for item in objects(dig(result.data, "sources"))
    ] == [
        ("sample", None),
        ("notes", None),
    ]
    assert status.data["checking"] is False
    assert {
        dig(item, "id"): dig(item, "sync", "unindexed_files")
        for item in as_yaml_list(dig(status.data, "sources"))
    } == {
        "sample": 0,
        "notes": 0,
    }
    assert {str(dig(item, "id")) for item in as_yaml_list(dig(found.data, "items"))} == {
        "doc-1",
        "doc-2",
    }
    assert not described.is_error


def test_normal_when_source_becomes_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """配信元の設定を壊して再読み込みすると、その配信元を外して返す（正常系）。"""
    # 準備
    sample = make_source("sample", sample_file_set(), git=False)
    env = make_server(sample)
    (sample.folder / "project-index.yaml").write_text(
        "name: sample\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n",
        encoding="utf-8",
    )
    # 実行
    result = env.call_admin("reload", format="json")
    # 検証
    searched = env.call("search_docs", cwd=str(sample.folder), source="sample")
    not_served = as_yaml_list(result.data["not_served"])
    assert [dig(item, "id") for item in not_served] == ["sample"]
    assert any("documents[0].paths" in error for error in strings(dig(not_served, 0, "errors")))
    assert searched.is_error
    assert searched.text.startswith("SourceNotServedError")


def test_error_when_terminal_config_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """端末の設定がスキーマに違反すると、配信元の一覧を変えずに断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    env = make_server(sample)
    env.settings_path.write_text(
        env.settings_path.read_text(encoding="utf-8").replace("    config:", "    configs:"),
        encoding="utf-8",
    )
    # 実行
    result = env.call_admin("reload")
    # 検証
    searched = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    assert result.is_error
    assert "sources[0].config" in result.text
    assert not searched.is_error


def test_normal_when_terminal_config_has_unknown_top_level_key(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """端末の設定の最上位に知らないキーがあっても再読み込みし、キーのパスを警告のログと引数なしの describe の警告に残す（正常系）。"""
    # 準備
    sample = make_source("sample", sample_file_set(), git=False)
    env = make_server(sample)
    env.settings_extra = "mindstella:\n  threads: 3"
    env.rewrite_settings(sample)
    (sample.folder / "project-index.yaml").write_text(
        sample_config_text(description="書き換えた説明"), encoding="utf-8"
    )
    caplog.set_level(logging.WARNING)
    # 実行
    result = env.call_admin("reload", format="json")
    # 検証
    described = env.call("describe", cwd=str(sample.folder), format="json")
    assert not result.is_error
    assert "not_served" not in result.data
    assert [dig(item, "description") for item in as_yaml_list(dig(described.data, "sources"))] == [
        "書き換えた説明"
    ]
    assert len([w for w in strings(dig(described.data, "warnings")) if "mindstella" in w]) == 1
    assert any(
        "mindstella" in record.getMessage() and str(env.settings_path) in record.getMessage()
        for record in caplog.records
    )


def test_normal_when_reloaded_before_checks_finish(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前の検査を待たずに応答し、前の検査の結果で後の結果を上書きしない（正常系）。"""
    # 準備
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def stale_check(store: DocumentStore, source: ServedSource) -> SyncReport:
        calls.append(source.id)
        report = check_sync(store, source)
        # 起動の後の 1 回と 2 回目の再読み込みの検査は本物の結果、1 回目の再読み込みの検査は合図まで止めて 5 件の結果
        if len(calls) != 2:
            return report
        entered.set()
        release.wait(timeout=CHECK_WAIT_SEC)
        return dataclasses.replace(report, unindexed_files=[f"stale-{i}.py" for i in range(5)])

    monkeypatch.setattr(source_checks_module, "check_sync", stale_check)
    env = make_server(make_source("sample", sample_sync_file_set(1), git=False))
    env.wait_background()
    # 実行
    first = env.call_admin("reload", format="json")
    reached = entered.wait(timeout=CHECK_WAIT_SEC)
    second = env.call_admin("reload", format="json")
    answered_while_blocked = not release.is_set()
    release.set()
    env.wait_background()
    status = env.call_admin("status", format="json")
    # 検証
    [source] = as_yaml_list(dig(status.data, "sources"))
    assert not first.is_error
    assert reached
    assert not second.is_error
    assert answered_while_blocked
    assert dig(source, "sync", "unindexed_files") == 1
    assert len(calls) == 3


def test_normal_when_reload_fails_transiently(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    time_out_git: TimeOutGit,
    commit_all: Callable[..., str],
    sample_config_text: Callable[..., str],
) -> None:
    """時間切れになった配信元は前の設定で配信を続け、自動の再試行で更新後の設定に差し替える（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes")
    # 読み込みの最初の呼び出し（リポジトリの直下）を時間切れにする
    timeouts = time_out_git(
        lambda args, cwd: cwd == sample.folder and args[:2] == ["rev-parse", "--show-toplevel"],
        interval=0.1,
        started=False,
    )
    env = make_server(sample, notes)
    env.wait_background()
    commit_all(
        sample.folder, {"project-index.yaml": sample_config_text(description="書き換えた説明")}
    )
    timeouts.start()
    # 実行
    result = env.call_admin("reload", format="json")
    found = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    timeouts.finish()
    wait_for(
        lambda: "retry_reason" not in env.source_statuses()["sample"],
        "sample を再試行で読み込まなかった",
    )
    described = env.call("describe", cwd=str(sample.folder), format="json")
    after = env.source_statuses()["sample"]
    # 検証
    reloaded = {str(row["id"]): row for row in objects(result.data["sources"])}
    assert not result.is_error
    assert "removed" not in result.data
    assert "not_served" not in result.data
    assert reloaded["sample"]["status"] == "serving"
    assert "timeouts.git_sec を超えたため止めました" in str(reloaded["sample"]["retry_reason"])
    assert not found.is_error
    assert "doc-1" in found.text
    assert [dig(item, "description") for item in as_yaml_list(dig(described.data, "sources"))] == [
        "書き換えた説明"
    ]
    assert after["status"] == "serving"


def test_error_when_source_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """配信元の読み込みが管理の MCP の上限までに終了しなければ、再読み込みせずに読み込み中である旨を返却する（異常系）。"""
    # 準備
    loading = make_loading_server(
        make_source("sample"),
        settings_extra="timeouts: {admin_mcp_source_load_sec: 3, source_load_sec: 1}\n",
    )
    env = loading.env
    # 実行
    started = time.monotonic()
    first = env.call_admin("reload")
    elapsed = time.monotonic() - started
    loading.finish()
    second = env.call_admin("reload")
    # 検証
    assert first.is_error
    assert first.text.startswith(
        "SourceLoadingError: 配信元 sample を読み込み中です"
        "（上限 3 秒・設定のキー timeouts.admin_mcp_source_load_sec）"
    )
    assert elapsed >= 3
    assert not second.is_error
