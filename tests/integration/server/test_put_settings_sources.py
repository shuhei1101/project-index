from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from project_index.features.settings.query import load_terminal_config
from project_index.shared.narrowing import as_yaml_object
from project_index.shared.settings import load_settings
from tests.conftest import dig, load_yaml
from tests.integration.server.conftest import note_direct_commit_files

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.integration.server.conftest import ServerEnv, SourceSpec


ORIGIN = {"Origin": "http://127.0.0.1:8786"}
SETTINGS_EXTRA = "# 取り込みの保持日数（コメントは保つ）\nseen_retention_days: 5\n"
BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"


def _row(source: SourceSpec, **overrides: object) -> dict[str, object]:
    """PUT の本文の `sources[]` の 1 行を作る。"""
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
    """配信元を追加して保存し、再起動せずに配信する（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, settings_extra=SETTINGS_EXTRA)
    sample_before = load_terminal_config(env.settings_path, settings=load_settings()).sources[0]
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample), _row(extra, config=str(extra.config[0]))],
        },
        headers=ORIGIN,
    )
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    docs = env.client.get("/sources/extra/docs")
    described = env.call("describe", cwd=str(extra.folder))
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in response.json()["sources"]] == [
        ("sample", "serving"),
        ("extra", "serving"),
    ]
    saved = load_terminal_config(env.settings_path, settings=load_settings())
    assert [entry.id for entry in saved.sources] == ["sample", "extra"]
    assert saved.sources[0] == sample_before
    assert SETTINGS_EXTRA in text
    assert dig(load_yaml(text), "sources", 1, "config") == [str(dig(extra.config, 0))]
    assert docs.status_code == 200
    assert "extra" in described.text
    assert response.json()["version"] == env.client.get("/settings/sources").json()["version"]


def test_normal_when_source_disabled(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """enabled: false で保存し、配信を止める（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, extra)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample), _row(extra, enabled=False)],
        },
        headers=ORIGIN,
    )
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    assert response.status_code == 200
    assert {row["id"]: row["status"] for row in response.json()["sources"]} == {
        "sample": "serving",
        "extra": "disabled",
    }
    assert "enabled: false" in text
    assert env.client.get("/sources/extra/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200


def test_normal_when_source_deleted(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """行を除いて保存し、配信元のフォルダは残す（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, extra)
    extra_files = sorted(str(path) for path in extra.folder.rglob("*.yaml"))
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample)],
        },
        headers=ORIGIN,
    )
    # 検証
    text = env.settings_path.read_text(encoding="utf-8")
    assert response.status_code == 200
    assert "id: extra" not in text
    assert "id: sample" in text
    assert sorted(str(path) for path in extra.folder.rglob("*.yaml")) == extra_files
    assert env.client.get("/sources/extra/docs").status_code == 404


def test_normal_when_added_source_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """端末の設定は保存し、再読み込みの検証で配信元を外す（正常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    env = make_server(sample)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample), _row(broken)],
        },
        headers=ORIGIN,
    )
    # 検証
    rows = {row["id"]: row for row in response.json()["sources"]}
    assert response.status_code == 200
    assert rows["broken"]["status"] == "not_served"
    assert any(error["path"] == "documents[0].paths" for error in rows["broken"]["errors"])
    assert "id: broken" in env.settings_path.read_text(encoding="utf-8")
    assert env.client.get("/sources/broken/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200


def test_error_when_cross_origin(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """画面と別のオリジンからの保存を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample)
    before = env.settings_path.read_bytes()
    body = {"sources": [_row(sample), _row(extra)]}
    # 実行
    cross_origin = env.client.put(
        "/settings/sources", json=body, headers={"Origin": "http://127.0.0.1:9999"}
    )
    cross_site = env.client.put(
        "/settings/sources", json=body, headers={"Sec-Fetch-Site": "cross-site"}
    )
    # 検証
    assert cross_origin.status_code == 403
    assert cross_site.status_code == 403
    assert env.settings_path.read_bytes() == before
    assert env.client.get("/sources/sample/docs").status_code == 200


def test_error_when_schema_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """スキーマに通らない保存を断り、違反を全て返す（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample)
    snapshot = env.settings_path.read_bytes()
    body = {
        "sources": [
            _row(sample),
            _row(extra, id="Sample Docs", scope={"read": [""]}),
        ]
    }
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={"expectedVersion": env.client.get("/settings/sources").json()["version"], **body},
        headers=ORIGIN,
    )
    # 検証
    paths = [error["path"] for error in response.json()["errors"]]
    assert response.status_code == 422
    assert "sources[1].id" in paths
    assert any(path.startswith("sources[1].scope.read") for path in paths)
    assert all(error["reason"] for error in response.json()["errors"])
    assert env.settings_path.read_bytes() == snapshot
    assert env.client.get("/sources/sample/docs").status_code == 200


def test_normal_when_unsent_keys_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """行に含めなかったキーを、ファイルの同じ配信元の行の今の値で残す（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra", outside_read=False, scope_write=[make_source("other").folder])
    env = make_server(sample, extra)
    before = load_terminal_config(env.settings_path, settings=load_settings()).sources[1]
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample, enabled=False), _row(extra)],
        },
        headers=ORIGIN,
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert response.status_code == 200
    assert {row["id"]: row["status"] for row in response.json()["sources"]} == {
        "sample": "disabled",
        "extra": "serving",
    }
    assert dig(rows, 0, "enabled") is False
    assert dig(rows, 1, "outside_read") is False
    assert dig(rows, 1, "scope", "write") == before.scope.write


def test_normal_when_sent_keys_override(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """行に含めたキーは、ファイルの同じ配信元の行の値より送信した値で記載する（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra", outside_read=False)
    env = make_server(sample, extra)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample), _row(extra, outside_read=True)],
        },
        headers=ORIGIN,
    )
    listed = env.client.get("/settings/sources")
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert response.status_code == 200
    assert "outside_read" not in as_yaml_object(dig(rows, 1))
    assert {row["id"]: row["outsideRead"] for row in listed.json()["sources"]}["extra"] is True


def test_normal_when_version_matched(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """取得した内容のバージョンを添えた保存を受ける（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample, extra)
    version = env.client.get("/settings/sources").json()["version"]
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={"expectedVersion": version, "sources": [_row(sample)]},
        headers=ORIGIN,
    )
    # 検証
    assert response.status_code == 200
    assert response.json()["version"] != version
    assert [
        entry.id
        for entry in load_terminal_config(env.settings_path, settings=load_settings()).sources
    ] == ["sample"]


def test_error_when_version_outdated(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """取得した後に書き換えられた端末の設定への保存を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample)
    version = env.client.get("/settings/sources").json()["version"]
    added = env.client.post(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "source": _row(extra),
        },
        headers=ORIGIN,
    ).json()["version"]
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={"expectedVersion": version, "sources": [_row(sample)]},
        headers=ORIGIN,
    )
    # 検証
    assert response.status_code == 409
    assert response.json()["current"] == added
    assert "id: extra" in env.settings_path.read_text(encoding="utf-8")
    assert env.client.get("/sources/extra/docs").status_code == 200


UNKNOWN_KEY_EXTRA = "# MindStella の設定\nmindstella:\n  threads: 3  # 同時に動かす数\n"


def test_normal_when_unknown_top_level_key_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """最上位の知らないキーを違反にせずに保存し、ファイルの値とコメントを残して警告で返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    env = make_server(sample, settings_extra=UNKNOWN_KEY_EXTRA)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample)],
        },
    )
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in body["sources"]] == [("sample", "serving")]
    assert [warning["path"] for warning in body["warnings"]] == ["mindstella"]
    assert UNKNOWN_KEY_EXTRA in env.settings_path.read_text(encoding="utf-8")


def test_error_when_version_missing(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """内容のバージョンを添えない保存を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    env = make_server(sample)
    before = env.settings_path.read_bytes()
    # 実行
    response = env.client.put(
        "/settings/sources", json={"sources": [_row(sample), _row(extra)]}, headers=ORIGIN
    )
    # 検証
    assert response.status_code == 400
    assert [error["path"] for error in response.json()["errors"]] == ["expectedVersion"]
    assert env.settings_path.read_bytes() == before
    assert env.client.get("/sources/extra/docs").status_code == 404


def test_normal_when_unsent_storage_kept(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """行に含めなかった storage を、ファイルの同じ配信元の行の今の値で残す（正常系）。"""
    # 準備
    sample = make_source("sample")
    company = make_source("company", storage="disk")
    env = make_server(sample, company)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [_row(sample, enabled=False), _row(company)],
        },
        headers=ORIGIN,
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    assert response.status_code == 200
    assert {row["id"]: row["status"] for row in response.json()["sources"]}["company"] == "serving"
    assert dig(rows, 1, "storage") == {"type": "disk"}
    assert env.client.get("/sources/company/refs").json()["git"] is False


def test_normal_when_unsent_direct_commit_kept(
    tmp_path: Path, make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """行に含めなかった direct_commit を、ファイルの同じ配信元の行の今の値で残す（正常系）。"""
    # 準備
    work = tmp_path / "work"
    other = tmp_path / "other"
    note = tmp_path / "note"
    sample = make_source("sample")
    extra = dataclasses.replace(
        make_source("extra", note_direct_commit_files("extra")),
        direct_commit_scope=[work],
        direct_commit_kinds={"note": [note]},
    )
    env = make_server(sample, extra)
    # 実行
    response = env.client.put(
        "/settings/sources",
        json={
            "expectedVersion": env.client.get("/settings/sources").json()["version"],
            "sources": [
                _row(sample, enabled=False),
                _row(extra, direct_commit={"scope": [str(other)]}),
            ],
        },
        headers=ORIGIN,
    )
    # 検証
    rows = load_yaml(env.settings_path.read_text(encoding="utf-8"))["sources"]
    statuses = {row["id"]: row["status"] for row in response.json()["sources"]}
    assert response.status_code == 200
    assert (statuses["sample"], statuses["extra"]) == ("disabled", "serving")
    assert dig(rows, 1, "direct_commit") == {"scope": [str(other)], "kinds": {"note": [str(note)]}}
    assert "direct_commit" not in as_yaml_object(dig(rows, 0))
