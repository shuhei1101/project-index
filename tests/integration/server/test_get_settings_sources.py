from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from tests.integration.server.conftest import note_direct_commit_files

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.integration.server.conftest import ServerEnv, SourceSpec

BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """配信元の一覧を配信中で返す（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    # 実行
    response = env.client.get("/settings/sources")
    again = env.client.get("/settings/sources")
    env.rewrite_settings()
    empty = env.client.get("/settings/sources")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert body["settingsPath"] == str(env.settings_path)
    assert [(row["id"], row["status"]) for row in body["sources"]] == [("sample", "serving")]
    assert body["sources"][0]["config"] == [str(source.config[0])]
    assert body["sources"][0]["scope"]["read"] == [str(source.folder)]
    assert len(body["version"]) == 6
    assert again.json()["version"] == body["version"]
    assert empty.status_code == 200
    assert empty.json()["sources"] == []


def test_normal_when_source_not_served(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """配信していない・無効・設定が古い配信元を状態と理由つきで返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    legacy_config = sample_config_text(name="legacy", version="0")
    legacy = make_source("legacy", sample_file_set(**{"project-index.yaml": legacy_config}))
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    archive = make_source("archive", enabled=False)
    env = make_server(sample, legacy, broken, archive)
    # 実行
    response = env.client.get("/settings/sources")
    # 検証
    rows = {row["id"]: row for row in response.json()["sources"]}
    assert response.status_code == 200
    assert rows["sample"]["status"] == "serving"
    assert rows["legacy"]["status"] == "serving"
    assert rows["legacy"]["configVersion"] == {"config": "0", "server": "3"}
    assert rows["broken"]["status"] == "not_served"
    assert any(
        error["path"] == "documents[0].paths" and "必須" in error["reason"]
        for error in rows["broken"]["errors"]
    )
    assert rows["archive"]["status"] == "disabled"


def test_normal_when_pending_reload(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """手で直して再読み込みしていない行を pending_reload で返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    other = make_source("other")
    fresh = make_source("fresh")
    env = make_server(sample, other)
    env.rewrite_settings(other, fresh, sample)
    # 実行
    response = env.client.get("/settings/sources")
    # 検証
    rows = response.json()["sources"]
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in rows] == [
        ("other", "serving"),
        ("fresh", "pending_reload"),
        ("sample", "serving"),
    ]


def test_normal_when_outside_read_false(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """端末の設定の outside_read を行の outsideRead で返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra", outside_read=False)
    env = make_server(sample, extra)
    # 実行
    response = env.client.get("/settings/sources")
    # 検証
    assert response.status_code == 200
    assert {row["id"]: row["outsideRead"] for row in response.json()["sources"]} == {
        "sample": True,
        "extra": False,
    }


def test_normal_when_unknown_top_level_key(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """端末の設定の最上位の知らないキーを、配信元の一覧と一緒に警告で返す（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source, settings_extra="mindstella:\n  threads: 3\n")
    # 実行
    response = env.client.get("/settings/sources")
    env.settings_extra = ""
    env.rewrite_settings(source)
    without = env.client.get("/settings/sources")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in body["sources"]] == [("sample", "serving")]
    assert [warning["path"] for warning in body["warnings"]] == ["mindstella"]
    assert without.json()["warnings"] == []


def test_normal_when_storage_given(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """storage を持つ行だけに storage.type を返す（正常系）。"""
    # 準備
    env = make_server(make_source("sample"), make_source("company", storage="disk"))
    # 実行
    response = env.client.get("/settings/sources")
    # 検証
    rows = {row["id"]: row for row in response.json()["sources"]}
    assert response.status_code == 200
    assert rows["company"]["storage"] == {"type": "disk"}
    assert "storage" not in rows["sample"]


def test_normal_when_direct_commit_given(
    tmp_path: Path, make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """direct_commit を持つ行だけに directCommit を返却する（正常系）。"""
    # 準備
    work = tmp_path / "work"
    note = tmp_path / "note"
    extra = dataclasses.replace(
        make_source("extra", note_direct_commit_files("extra")),
        direct_commit_scope=[work],
        direct_commit_kinds={"note": [note]},
    )
    env = make_server(make_source("sample"), extra)
    # 実行
    response = env.client.get("/settings/sources")
    # 検証
    rows = {row["id"]: row for row in response.json()["sources"]}
    assert response.status_code == 200
    assert rows["extra"]["directCommit"] == {
        "scope": [str(work)],
        "kinds": {"note": [str(note)]},
        "writeApiKinds": [],
        "writeApiConfig": False,
    }
    assert "directCommit" not in rows["sample"]
