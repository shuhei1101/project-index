from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from tests.conftest import dig, load_yaml
from tests.integration.server.conftest import loaded_logs

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from tests.integration.server.conftest import ServerEnv, SourceSpec


SETTINGS_EXTRA = "# 取り込みの保持日数（コメントは保つ）\nseen_retention_days: 5\n"


def _version(env: ServerEnv) -> str:
    """端末の設定の取得の内容のバージョンを返す。"""
    return env.client.get("/settings/sources").json()["version"]


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """指した行だけを削除し、その配信元を配信から除外する（正常系）。"""
    # 準備
    extra = make_source("extra")
    env = make_server(make_source("sample"), extra, settings_extra=SETTINGS_EXTRA)
    before = as_yaml_object(
        dig(load_yaml(env.settings_path.read_text(encoding="utf-8")), "sources", 0)
    )
    folder_before = sorted(path.name for path in extra.folder.rglob("*"))
    served = env.handlers.registry.get("sample")
    version = _version(env)
    # 実行
    response = env.client.delete(f"/settings/sources/extra?expectedVersion={version}")
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    body = response.json()
    assert response.status_code == 200
    assert body["version"] != version
    assert [row["id"] for row in body["sources"]] == ["sample"]
    assert load_yaml(text)["sources"] == [before]
    assert SETTINGS_EXTRA in text
    assert sorted(path.name for path in extra.folder.rglob("*")) == folder_before
    assert env.client.get("/sources/extra/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert env.handlers.registry.get("sample") is served


def test_error_when_version_outdated(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """取得した後に書き換えられた端末の設定からの削除を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    version = _version(env)
    with env.settings_path.open("a", encoding="utf-8") as file:
        file.write("# memo\n")
    edited = _version(env)
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.delete(f"/settings/sources/extra?expectedVersion={version}")
    # 検証
    assert response.status_code == 409
    assert response.json()["current"] == edited
    assert env.settings_path.read_text(encoding="utf-8") == before
    assert env.client.get("/sources/extra/docs").status_code == 200


def test_error_when_row_not_found(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """指した ID の行が無い削除を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"))
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.delete(f"/settings/sources/extra?expectedVersion={_version(env)}")
    # 検証
    assert response.status_code == 404
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_version_missing(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """expectedVersion が無い削除を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    before = env.settings_path.read_text(encoding="utf-8")
    # 実行
    response = env.client.delete("/settings/sources/extra")
    # 検証
    assert response.status_code == 400
    assert env.settings_path.read_text(encoding="utf-8") == before


def test_error_when_cross_origin(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """ブラウザからの別のオリジンの削除を断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"))
    before = env.settings_path.read_bytes()
    # 実行
    response = env.client.delete(
        f"/settings/sources/extra?expectedVersion={_version(env)}",
        headers={"Origin": "http://127.0.0.1:9999"},
    )
    # 検証
    assert response.status_code == 403
    assert env.settings_path.read_bytes() == before


UNKNOWN_KEY_EXTRA = "# MindStella の設定\nmindstella:\n  threads: 3  # 同時に動かす数\n"


def test_normal_when_unknown_top_level_key_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """最上位の知らないキーを違反にせずに 1 行を削除し、ファイルの値とコメントを残して警告で返す（正常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("extra"), settings_extra=UNKNOWN_KEY_EXTRA)
    version = _version(env)
    # 実行
    response = env.client.delete(f"/settings/sources/extra?expectedVersion={version}")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert [warning["path"] for warning in body["warnings"]] == ["mindstella"]
    assert UNKNOWN_KEY_EXTRA in env.settings_path.read_text(encoding="utf-8")


def test_normal_when_other_worktree_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """配信元を削除しても、読み込み済みのほかの配信元のワークツリーを再び読み込まない（正常系）。"""
    # 準備
    sample = make_source("sample")
    worktree = add_worktree(sample.folder, "y")
    env = make_server(sample, make_source("extra"))
    caplog.set_level(logging.INFO)
    in_worktree = {"cwd": str(sample.folder), "worktree": str(worktree), "format": "json"}
    before = env.call("search_docs", **in_worktree)
    # 実行
    response = env.client.delete(f"/settings/sources/extra?expectedVersion={_version(env)}")
    after = env.call("search_docs", **in_worktree)
    # 検証
    assert response.status_code == 200
    assert len(loaded_logs(caplog, worktree)) == 1
    assert [dig(item, "id") for item in as_yaml_list(before.data["items"])] == ["doc-1", "doc-2"]
    assert after.data["items"] == before.data["items"]


def test_normal_when_folder_added_with_other_id(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """読み込み済みの配信元を削除した後、同じフォルダを別の id で追加すると、削除した配信元の内容を使用しない（正常系）。"""
    # 準備
    related = [{"to": "doc-2", "type": "references"}]
    files = sample_file_set(
        **{"docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", related=related)}
    )
    extra = make_source("extra", files, git=False)
    env = make_server(make_source("sample"), extra)
    env.call("search_docs", cwd=str(extra.folder), source="extra")
    # 実行
    deleted = env.client.delete(f"/settings/sources/extra?expectedVersion={_version(env)}")
    added = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": _version(env),
            "source": {
                "id": "again",
                "config": [str(extra.config[0])],
                "scope": {"read": [str(extra.folder)]},
            },
        },
    )
    traced = env.call(
        "trace_related",
        cwd=str(extra.folder),
        source="again",
        from_ids=["doc-1"],
        direction="out",
        format="json",
    )
    # 検証
    items = as_yaml_list(traced.data["items"])
    assert [deleted.status_code, added.status_code] == [200, 201]
    assert [dig(item, "id") for item in items] == ["doc-2"]
    assert "source" not in as_yaml_object(items[0])
