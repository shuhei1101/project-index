from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING

from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from tests.conftest import dig, load_yaml, strings
from tests.integration.server.conftest import (
    SAMPLE_SCHEMA,
    loaded_logs,
    note_direct_commit_files,
    sample_config,
    sample_files,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from tests.integration.server.conftest import ServerEnv, SourceSpec


ORIGIN = {"Origin": "http://127.0.0.1:8786"}
SETTINGS_EXTRA = "# 取り込みの保持日数（コメントは保つ）\nseen_retention_days: 5\n"


def _version(env: ServerEnv) -> str:
    """端末の設定の取得の内容のバージョンを返す。"""
    return env.client.get("/settings/sources").json()["version"]


def _append_unnamed_row(env: ServerEnv, source: SourceSpec) -> None:
    """`id` を省いて配信元を指す行を、端末の設定の末尾に手で書き足す。"""
    with env.settings_path.open("a", encoding="utf-8") as file:
        file.write(f"  - config: [{source.config[0]}]\n")


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """指した行の送信したキーだけを変更し、その配信元だけを再読み込みする（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    extra = dataclasses.replace(extra, scope_write=[extra.folder])
    env = make_server(sample, extra, settings_extra=SETTINGS_EXTRA)
    before = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    served = env.handlers.registry.get("sample")
    version = _version(env)
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": version, "source": {"outside_read": False}},
    )
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    rows = load_yaml(text)["sources"]
    body = response.json()
    assert response.status_code == 200
    assert body["version"] != version
    assert ("extra", "serving") in [(row["id"], row["status"]) for row in body["sources"]]
    assert dig(rows, 1, "outside_read") is False
    assert dig(rows, 1, "scope") == dig(before, 1, "scope")
    assert dig(rows, 0) == dig(before, 0)
    assert SETTINGS_EXTRA in text
    assert env.handlers.registry.get("sample") is served
    assert env.client.get("/sources/sample/docs").status_code == 200
    listed = env.client.get("/settings/sources").json()["sources"]
    assert [row["outsideRead"] for row in listed if row["id"] == "extra"] == [False]


def test_normal_when_row_without_id(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """id を省いた行を配信元の設定の name で指す（正常系）。"""
    # 準備
    notes = make_source(
        "notes", sample_files(**{"project-index.yaml": sample_config(name="notes")})
    )
    env = make_server(make_source("sample"))
    _append_unnamed_row(env, notes)
    version = _version(env)
    # 実行
    response = env.client.patch(
        "/settings/sources/notes",
        json={"expectedVersion": version, "source": {"enabled": False}},
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert response.status_code == 200
    assert response.json()["sources"][1]["id"] == "sources[1]"
    assert response.json()["sources"][1]["status"] == "disabled"
    assert dig(rows, 1, "enabled") is False
    assert "id" not in as_yaml_object(dig(rows, 1))


def test_error_when_version_outdated(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """取得した後に書き換えられた端末の設定への変更を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    version = _version(env)
    with env.settings_path.open("a", encoding="utf-8") as file:
        file.write("# memo\n")
    edited = _version(env)
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": version, "source": {"outside_read": False}},
    )
    # 検証
    assert response.status_code == 409
    assert response.json()["current"] == edited
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_row_not_found(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """指した ID の行が無い変更を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"))
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": _version(env), "source": {"enabled": False}},
    )
    # 検証
    assert response.status_code == 404
    assert response.json()["sourceId"] == "extra"
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_schema_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """配信元の ID が変わる変更と、変更後がスキーマに通らない変更を断る（異常系）。"""
    # 準備
    notes = make_source(
        "notes", sample_files(**{"project-index.yaml": sample_config(name="notes")})
    )
    memo = make_source("memo", sample_files(**{"project-index.yaml": sample_config(name="memo")}))
    env = make_server(make_source("sample"), make_source("extra"))
    _append_unnamed_row(env, notes)
    version = _version(env)
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    empty_glob = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": version, "source": {"scope": {"read": [""]}}},
    )
    id_change = env.client.patch(
        "/settings/sources/notes",
        json={"expectedVersion": version, "source": {"config": [str(memo.config[0])]}},
    )
    # 検証
    assert empty_glob.status_code == 422
    assert id_change.status_code == 422
    assert empty_glob.json()["errors"]
    assert id_change.json()["errors"][0]["path"] == "source.config"
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_cross_origin(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """ブラウザからの別のオリジンの変更を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    before = env.settings_path.read_bytes()
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": _version(env), "source": {"enabled": False}},
        headers={"Origin": "http://127.0.0.1:9999"},
    )
    # 検証
    assert response.status_code == 403
    assert env.settings_path.read_bytes() == before


def test_error_when_argument_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """内容のバージョンが無い変更と、source に id を含む変更を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    version = _version(env)
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    missing = env.client.patch("/settings/sources/extra", json={"source": {"enabled": False}})
    with_id = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": version, "source": {"id": "other"}},
    )
    # 検証
    assert missing.status_code == 400
    assert with_id.status_code == 400
    assert missing.json()["errors"]
    assert with_id.json()["errors"]
    assert env.settings_path.read_text(encoding="utf-8") == before


UNKNOWN_KEY_EXTRA = "# MindStella の設定\nmindstella:\n  threads: 3  # 同時に動かす数\n"


def test_normal_when_unknown_top_level_key_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """最上位の知らないキーを違反にせずに 1 行を変更し、ファイルの値とコメントを残して警告で返す（正常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"), settings_extra=UNKNOWN_KEY_EXTRA)
    version = _version(env)
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={"expectedVersion": version, "source": {"outside_read": False}},
    )
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert [warning["path"] for warning in body["warnings"]] == ["mindstella"]
    assert UNKNOWN_KEY_EXTRA in env.settings_path.read_text(encoding="utf-8")


def test_normal_when_storage_changed(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """1 行の storage.type を disk に変え、その配信元を disk の配信元として再読み込みする（正常系）。"""
    # 準備
    env = make_server(make_source("sample"))
    before = as_yaml_object(
        dig(load_yaml(env.settings_path.read_text(encoding="utf-8")), "sources", 0)
    )
    version = _version(env)
    # 実行
    response = env.client.patch(
        "/settings/sources/sample",
        json={"expectedVersion": version, "source": {"storage": {"type": "disk"}}},
    )
    # 検証
    row = as_yaml_object(
        dig(load_yaml(env.settings_path.read_text(encoding="utf-8")), "sources", 0)
    )
    assert response.status_code == 200
    assert response.json()["version"] != version
    assert dig(row, "storage") == {"type": "disk"}
    assert {key: value for key, value in row.items() if key != "storage"} == before
    assert env.client.get("/sources/sample/refs").json()["git"] is False


def test_normal_when_direct_commit_changed(
    tmp_path: Path, make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """direct_commit の送信したキーだけを重ね、送信しなかったキーは今の値を残す（正常系）。"""
    # 準備
    work = tmp_path / "work"
    note = tmp_path / "note"
    extra = dataclasses.replace(
        make_source("extra", note_direct_commit_files("extra")), direct_commit_scope=[work]
    )
    env = make_server(make_source("sample"), extra)
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={
            "expectedVersion": _version(env),
            "source": {"direct_commit": {"kinds": {"note": [str(note)]}}},
        },
    )
    # 検証
    row = as_yaml_object(
        dig(load_yaml(env.settings_path.read_text(encoding="utf-8")), "sources", 1)
    )
    got = {item["id"]: item for item in env.client.get("/settings/sources").json()["sources"]}
    assert response.status_code == 200
    assert ("extra", "serving") in [
        (item["id"], item["status"]) for item in response.json()["sources"]
    ]
    assert dig(row, "direct_commit") == {"scope": [str(work)], "kinds": {"note": [str(note)]}}
    assert got["extra"]["directCommit"] == {
        "scope": [str(work)],
        "kinds": {"note": [str(note)]},
        "writeApiKinds": [],
        "writeApiConfig": False,
    }


def test_normal_when_other_worktree_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """配信元のフォルダを変更すると変更後のスキーマで検査した文書を返却し、読み込み済みのほかの配信元のワークツリーは再び読み込まない（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra", git=False)
    limited = SAMPLE_SCHEMA.replace("    title: 名前\n", "    title: 名前\n    maxLength: 1\n")
    changed = make_source(
        "changed", sample_files(**{"schemas/sample.schema.yaml": limited}), git=False
    )
    worktree = add_worktree(sample.folder, "y")
    env = make_server(sample, extra)
    caplog.set_level(logging.INFO)
    in_worktree = {"cwd": str(sample.folder), "worktree": str(worktree), "format": "json"}
    before = env.call("search_docs", **in_worktree)
    in_extra = {
        "cwd": str(extra.folder),
        "source": "extra",
        "filter": {"field": "id", "op": "eq", "values": ["doc-1"]},
        "view": "full",
        "format": "json",
    }
    env.call("search_docs", **in_extra)
    # 実行
    response = env.client.patch(
        "/settings/sources/extra",
        json={
            "expectedVersion": _version(env),
            "source": {"config": [str(changed.config[0])]},
        },
    )
    moved = env.call("search_docs", **in_extra)
    after = env.call("search_docs", **in_worktree)
    # 検証
    assert response.status_code == 200
    assert dig(moved.data, "items", 0, "path") == f"{changed.folder}/docs/doc-1.yaml"
    violations = [note for note in strings(moved.data["notes"]) if note.startswith("doc-1:")]
    assert len(violations) == 1
    assert "'文書 1' is too long" in violations[0]
    assert len(loaded_logs(caplog, worktree)) == 1
    assert [dig(item, "id") for item in as_yaml_list(before.data["items"])] == ["doc-1", "doc-2"]
    assert after.data["items"] == before.data["items"]
