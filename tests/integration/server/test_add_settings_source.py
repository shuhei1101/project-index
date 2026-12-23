from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from tests.conftest import dig, load_yaml
from tests.integration.server.conftest import (
    NO_RETRY_SEC,
    loaded_logs,
    note_direct_commit_files,
    shared_ref_files,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from project_index.features.settings.types import SourceEntry
    from tests.integration.server.conftest import (
        LoadHook,
        LoadResult,
        ServerEnv,
        SourceSpec,
        TimeOutGit,
    )


ORIGIN = {"Origin": "http://127.0.0.1:8786"}
SETTINGS_EXTRA = "# 取り込みの保持日数（コメントは保つ）\nseen_retention_days: 5\n"


def _row(source: SourceSpec, **overrides: object) -> dict[str, object]:
    """POST の本文の 1 行を作る。"""
    row: dict[str, object] = {
        "id": source.id,
        "config": [str(path) for path in source.config],
        "scope": {"read": [str(path) for path in source.scope_read]},
    }
    row.update(overrides)
    return row


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """同じ id の行が無ければ末尾に追加し、配信元を再読み込みする（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, settings_extra=SETTINGS_EXTRA)
    before = as_yaml_object(
        dig(load_yaml(env.settings_path.read_text(encoding="utf-8")), "sources", 0)
    )
    served = env.handlers.registry.get("sample")
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
        headers=ORIGIN,
    )
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    body = response.json()
    assert response.status_code == 201
    assert body["result"] == "added"
    assert [(row["id"], row["status"]) for row in body["sources"]] == [
        ("sample", "serving"),
        ("extra", "serving"),
    ]
    rows = as_yaml_list(load_yaml(text)["sources"])
    assert [dig(row, "id") for row in rows] == ["sample", "extra"]
    assert dig(rows, 0) == before
    assert SETTINGS_EXTRA in text
    assert env.client.get("/sources/extra/docs").status_code == 200
    assert body["version"] == env.client.get("/settings/sources").json()["version"]
    assert env.handlers.registry.get("sample") is served
    assert env.client.get("/sources/sample/docs").status_code == 200


def test_error_when_same_id_exists(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """同じ id の行があれば追加せず、内容が同じかを返す（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, extra)
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    same = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
        headers=ORIGIN,
    )
    other = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra, config=[str(sample.config[0])]),
        },
        headers=ORIGIN,
    )
    # 検証
    assert same.status_code == 409
    assert same.json()["same"] is True
    assert other.status_code == 409
    assert other.json()["same"] is False
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_schema_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """追加後の端末の設定がスキーマに通らない行を断る（異常系）。"""
    # 準備
    extra = make_source("extra")
    env = make_server(make_source("sample"))
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra, id="Sample Docs"),
        },
        headers=ORIGIN,
    )
    # 検証
    assert response.status_code == 422
    assert any(error["path"] == "sources[1].id" for error in response.json()["errors"])
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_version_outdated(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """取得した後に書き換えられた端末の設定への追加を断る（異常系）。"""
    # 準備
    extra = make_source("extra")
    env = make_server(make_source("sample"))
    version = env.client.get("/settings/sources").json()["version"]
    with env.settings_path.open("a", encoding="utf-8") as file:
        file.write("# memo\n")
    edited = env.client.get("/settings/sources").json()["version"]
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={"expectedVersion": version, "source": _row(extra)},
        headers=ORIGIN,
    )
    # 検証
    assert response.status_code == 409
    assert response.json()["current"] == edited
    assert env.settings_path.read_text(encoding="utf-8") == before


UNKNOWN_KEY_EXTRA = "# MindStella の設定\nmindstella:\n  threads: 3  # 同時に動かす数\n"


def test_normal_when_unknown_top_level_key_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """最上位の知らないキーを違反にせずに 1 行を追加し、ファイルの値とコメントを残して警告で返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, settings_extra=UNKNOWN_KEY_EXTRA)
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
    )
    # 検証
    body = response.json()
    assert response.status_code == 201
    assert body["result"] == "added"
    assert [warning["path"] for warning in body["warnings"]] == ["mindstella"]
    assert UNKNOWN_KEY_EXTRA in env.settings_path.read_text(encoding="utf-8")


def test_error_when_version_missing(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """内容のバージョンを添えない追加を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample)
    before = env.settings_path.read_bytes()
    # 実行
    response = env.client.post("/settings/sources", json={"source": _row(extra)}, headers=ORIGIN)
    # 検証
    assert response.status_code == 400
    assert [error["path"] for error in response.json()["errors"]] == ["expectedVersion"]
    assert env.settings_path.read_bytes() == before


def test_normal_when_storage_given(
    make_source: Callable[..., SourceSpec],
    make_local_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """storage.type: disk を持つ行を追加し、disk の配信元として読み込む（正常系）。"""
    # 準備
    company = make_local_source()
    env = make_server(make_source("sample"))
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(company, storage={"type": "disk"}),
        },
        headers=ORIGIN,
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert response.status_code == 201
    assert ("company", "serving") in [
        (row["id"], row["status"]) for row in response.json()["sources"]
    ]
    assert dig(rows, 1, "storage") == {"type": "disk"}


def test_normal_when_direct_commit_given(
    tmp_path: Path, make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """direct_commit を持つ行を追加し、既定値でないキーだけを端末の設定の行に記載する（正常系）。"""
    # 準備
    work = tmp_path / "work"
    other = tmp_path / "other"
    env = make_server(make_source("sample"))
    extra = make_source("extra", note_direct_commit_files("extra"))
    # 実行
    added = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra, direct_commit={"scope": [str(work)]}),
        },
        headers=ORIGIN,
    )
    same = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra, direct_commit={"scope": [str(work)]}),
        },
        headers=ORIGIN,
    )
    different = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra, direct_commit={"scope": [str(other)]}),
        },
        headers=ORIGIN,
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert added.status_code == 201
    assert ("extra", "serving") in [(row["id"], row["status"]) for row in added.json()["sources"]]
    assert dig(rows, 1, "direct_commit") == {"scope": [str(work)]}
    assert (same.status_code, same.json()["same"]) == (409, True)
    assert (different.status_code, different.json()["same"]) == (409, False)


def test_normal_when_other_worktree_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """配信元を追加しても、読み込み済みのほかの配信元のワークツリーを再び読み込まない（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    worktree = add_worktree(sample.folder, "y")
    env = make_server(sample)
    caplog.set_level(logging.INFO)
    in_worktree = {"cwd": str(sample.folder), "worktree": str(worktree), "format": "json"}
    before = env.call("search_docs", **in_worktree)
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
        headers=ORIGIN,
    )
    after = env.call("search_docs", **in_worktree)
    added = env.call("search_docs", cwd=str(extra.folder), source="extra", format="json")
    # 検証
    assert response.status_code == 201
    assert len(loaded_logs(caplog, worktree)) == 1
    assert [dig(item, "id") for item in as_yaml_list(before.data["items"])] == ["doc-1", "doc-2"]
    assert after.data["items"] == before.data["items"]
    assert [dig(item, "id") for item in as_yaml_list(added.data["items"])] == ["doc-1", "doc-2"]


def test_normal_when_other_source_waiting_retry(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    time_out_git: TimeOutGit,
    hook_load_source: Callable[[LoadHook], None],
) -> None:
    """1 行の追加の際に、値が変わっていない再試行中の行も再度読み込む（正常系）。"""
    # 準備
    sample = make_source("sample", shared_ref_files("sample", "specs"))
    notes = make_source("notes")
    shared = make_source("shared", enabled=False)
    extra = make_source("extra")
    timeouts = time_out_git(lambda _args, cwd: cwd == shared.folder, interval=NO_RETRY_SEC)
    loaded: list[str | None] = []

    def load(entry: SourceEntry, original: Callable[[], LoadResult]) -> LoadResult:
        loaded.append(entry.id)
        return original()

    env = make_server(sample, notes, shared)
    before = env.source_statuses()["sample"]
    timeouts.finish()
    hook_load_source(load)
    # 実行
    response = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
        headers=ORIGIN,
    )
    # 検証
    specs = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    added = env.call("search_docs", cwd=str(extra.folder), source="extra", view="ids")
    after = env.source_statuses()["sample"]
    assert "excluded_rows" in before
    assert "retry_reason" in before
    assert response.status_code == 201
    assert response.json()["result"] == "added"
    assert loaded == ["sample", "extra"]
    assert "specs-1" in specs.text
    assert "doc-1" in added.text
    assert "excluded_rows" not in after
    assert "retry_reason" not in after
