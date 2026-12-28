from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.query import UNKNOWN_KEY_REASON, load_terminal_config
from project_index.features.settings.types import (
    SourceAddResult,
    SourceEntry,
    SourcePatch,
    SourceWriteResult,
    TerminalConfig,
)
from project_index.features.sources.registry import SourceRegistry
from project_index.server.error_handlers import register_error_handlers
from project_index.server.routes import settings as route_module
from project_index.server.routes.settings import build_settings_router
from project_index.shared.errors import Violation
from project_index.shared.settings import load_settings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.settings.types import SourceStatus
    from project_index.server.deps import Handlers
    from project_index.shared.json_types import YamlObject

SETTINGS = (
    'version: "1"\n'
    "clone: /tmp/clone\n"
    "sources:\n"
    "  - id: a\n"
    "    config: /tmp/a/project-index.yaml\n"
    "  - id: b\n"
    "    config: /tmp/b/project-index.yaml\n"
)


class FakeRegistry(SourceRegistry):
    """決めた状態を返す配信元の一覧の偽物。"""

    def __init__(self, statuses: list[SourceStatus]) -> None:
        super().__init__(exclusion_check=search_exclude_violations)
        self._statuses = statuses

    def statuses(self) -> list[SourceStatus]:
        return self._statuses


def test_build_settings_router_when_get(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
) -> None:
    """行に状態を重ねる（正常系）。"""
    # 準備
    write_files(tmp_path, {"settings.yaml": SETTINGS + "    outside_read: false\n"})
    statuses = [
        make_status("a", 0, config=("/tmp/a/project-index.yaml",)),
        make_status(
            "b",
            1,
            "not_served",
            config=("/tmp/b/project-index.yaml",),
            errors=[Violation(path="documents[0].paths", rule="必須のキーが無い")],
        ),
    ]
    terminal = make_terminal_config(file=tmp_path / "settings.yaml")
    handlers = make_handlers(terminal=terminal, registry=FakeRegistry(statuses))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.get("/settings/sources")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert body["settingsPath"] == str(terminal.file)
    assert [row["id"] for row in body["sources"]] == ["a", "b"]
    assert body["sources"][0]["config"] == ["/tmp/a/project-index.yaml"]
    assert body["sources"][0]["status"] == "serving"
    assert body["sources"][1]["status"] == "not_served"
    assert body["sources"][1]["errors"] == [
        {"path": "documents[0].paths", "reason": "必須のキーが無い"}
    ]
    assert body["sources"][0]["outsideRead"] is True
    assert body["sources"][1]["outsideRead"] is False


def test_build_settings_router_when_pending_reload(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
) -> None:
    """再読み込みしていない行を pending_reload で返す（正常系）。"""
    # 準備
    settings = (
        'version: "1"\n'
        "clone: /tmp/clone\n"
        "sources:\n"
        "  - id: b\n"
        "    config: /tmp/b/project-index.yaml\n"
        "  - id: a\n"
        "    config: /tmp/a/project-index.yaml\n"
        "  - id: fresh\n"
        "    config: /tmp/fresh/project-index.yaml\n"
    )
    write_files(tmp_path, {"settings.yaml": settings})
    statuses = [
        make_status("a", 0, config=("/tmp/a/project-index.yaml",)),
        make_status("b", 1, config=("/tmp/b/project-index.yaml",)),
    ]
    terminal = make_terminal_config(file=tmp_path / "settings.yaml")
    handlers = make_handlers(terminal=terminal, registry=FakeRegistry(statuses))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.get("/settings/sources")
    # 検証
    rows = response.json()["sources"]
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in rows] == [
        ("b", "serving"),
        ("a", "serving"),
        ("fresh", "pending_reload"),
    ]


def test_build_settings_router_when_put(
    make_handlers: Callable[..., Handlers],
    make_status: Callable[..., SourceStatus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保存して状態を返す（正常系）。"""
    # 準備
    saved: list[list[SourceEntry]] = []
    versions: list[str] = []

    def fake_save_sources(sources: list[SourceEntry], **kwargs: object) -> SourceWriteResult:
        saved.append(list(sources))
        versions.append(cast("str", kwargs["expected_version"]))
        return SourceWriteResult(statuses=[make_status("a", 0)], version="d4e5f6")

    monkeypatch.setattr(route_module, "save_sources", fake_save_sources)
    handlers = make_handlers(
        settings_lock=threading.Lock(),
        registry=SourceRegistry(exclusion_check=search_exclude_violations),
    )
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    body = {
        "expectedVersion": "a1b2c3",
        "sources": [{"id": "a", "config": ["/tmp/a/project-index.yaml"]}],
    }
    # 実行
    response = client.put("/settings/sources", json=body, headers={"Sec-Fetch-Site": "same-origin"})
    # 検証
    assert response.status_code == 200
    assert response.json()["sources"][0]["status"] == "serving"
    assert saved[0][0].id == "a"
    assert versions == ["a1b2c3"]


def test_build_settings_router_when_post(
    make_handlers: Callable[..., Handlers],
    make_status: Callable[..., SourceStatus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 行を追加して 201、同じ id は 409（正常系）。"""
    # 準備
    results = [
        SourceAddResult(
            result="added", same=None, statuses=[make_status("a", 0)], version="d4e5f6"
        ),
        SourceAddResult(result="exists", same=True, statuses=[], version="a1b2c3"),
    ]

    def fake_add_source(source: SourceEntry, **kwargs: object) -> SourceAddResult:
        return results.pop(0)

    monkeypatch.setattr(route_module, "add_source", fake_add_source)
    handlers = make_handlers(
        settings_lock=threading.Lock(),
        registry=SourceRegistry(exclusion_check=search_exclude_violations),
    )
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    body = {
        "expectedVersion": "a1b2c3",
        "source": {"id": "a", "config": ["/tmp/a/project-index.yaml"]},
    }
    # 実行
    first = client.post("/settings/sources", json=body)
    second = client.post("/settings/sources", json=body)
    # 検証
    assert first.status_code == 201
    assert first.json()["result"] == "added"
    assert second.status_code == 409
    assert second.json()["result"] == "exists"
    assert second.json()["same"] is True


def test_build_settings_router_when_loading(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_handlers: Callable[..., Handlers],
) -> None:
    """読み込みが終わるまで待ってから行に状態を重ねる（正常系）。"""
    # 準備
    config = make_source_dir("sample")
    settings = f'version: "1"\nclone: /tmp/clone\nsources:\n  - id: sample\n    config: {config}\n'
    write_files(tmp_path, {"settings.yaml": settings})
    terminal = load_terminal_config(tmp_path / "settings.yaml", settings=load_settings())
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    handlers = make_handlers(terminal=terminal, registry=registry)
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    observed: YamlObject = {}

    async def scenario() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            request = asyncio.ensure_future(client.get("/settings/sources"))
            await asyncio.sleep(0.1)
            observed["done_before"] = request.done()
            await asyncio.to_thread(registry.reload, terminal)
            return await asyncio.wait_for(request, timeout=10)

    # 実行
    response = asyncio.run(scenario())
    # 検証
    assert observed["done_before"] is False
    assert response.status_code == 200
    assert [(row["id"], row["status"]) for row in response.json()["sources"]] == [
        ("sample", "serving")
    ]


def test_build_settings_router_when_get_version(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """取得に内容のバージョンを返す（正常系）。"""
    # 準備
    write_files(tmp_path, {"settings.yaml": 'version: "1"\nclone: /tmp/clone\n'})
    terminal = make_terminal_config(file=tmp_path / "settings.yaml")
    handlers = make_handlers(terminal=terminal, registry=FakeRegistry([]))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.get("/settings/sources")
    # 検証
    assert response.status_code == 200
    assert response.json()["version"] == "fd1feb"


def test_build_settings_router_when_patch(
    make_handlers: Callable[..., Handlers],
    make_status: Callable[..., SourceStatus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 行を変更して状態と内容のバージョンを返す（正常系）。"""
    # 準備
    received: list[tuple[str, SourcePatch, str]] = []

    def fake_patch_source(
        source_id: str, patch: SourcePatch, *, expected_version: str, **kwargs: object
    ) -> SourceWriteResult:
        received.append((source_id, patch, expected_version))
        return SourceWriteResult(statuses=[make_status("extra", 0)], version="d4e5f6")

    monkeypatch.setattr(route_module, "patch_source", fake_patch_source)
    handlers = make_handlers(registry=SourceRegistry(exclusion_check=search_exclude_violations))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    body = {"expectedVersion": "a1b2c3", "source": {"outside_read": False}}
    # 実行
    response = client.patch("/settings/sources/extra", json=body)
    # 検証
    assert response.status_code == 200
    assert response.json()["version"] == "d4e5f6"
    assert response.json()["sources"][0]["status"] == "serving"
    assert received[0][0] == "extra"
    assert received[0][1].outside_read is False
    assert received[0][2] == "a1b2c3"


def test_build_settings_router_when_delete(
    make_handlers: Callable[..., Handlers],
    make_status: Callable[..., SourceStatus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 行を削除して状態と内容のバージョンを返す（正常系）。"""
    # 準備
    received: list[tuple[str, str]] = []

    def fake_delete_source(
        source_id: str, *, expected_version: str, **kwargs: object
    ) -> SourceWriteResult:
        received.append((source_id, expected_version))
        return SourceWriteResult(statuses=[make_status("sample", 0)], version="d4e5f6")

    monkeypatch.setattr(route_module, "delete_source", fake_delete_source)
    handlers = make_handlers(registry=SourceRegistry(exclusion_check=search_exclude_violations))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.delete("/settings/sources/extra?expectedVersion=a1b2c3")
    # 検証
    assert response.status_code == 200
    assert response.json()["version"] == "d4e5f6"
    assert response.json()["sources"][0]["id"] == "sample"
    assert received == [("extra", "a1b2c3")]


def test_build_settings_router_when_delete_without_version(
    make_handlers: Callable[..., Handlers],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除に expectedVersion が無い（異常系）。"""
    # 準備
    received: list[str] = []

    def fake_delete_source(source_id: str, **kwargs: object) -> SourceWriteResult:
        received.append(source_id)
        return SourceWriteResult(statuses=[], version="d4e5f6")

    monkeypatch.setattr(route_module, "delete_source", fake_delete_source)
    handlers = make_handlers(registry=SourceRegistry(exclusion_check=search_exclude_violations))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.delete("/settings/sources/extra")
    # 検証
    assert response.status_code == 422
    assert received == []


def test_build_settings_router_when_write_without_version(
    make_handlers: Callable[..., Handlers],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保存・1 行の追加に expectedVersion が無い（異常系）。"""
    # 準備
    calls: list[str] = []

    def fake_save_sources(sources: list[SourceEntry], **kwargs: object) -> SourceWriteResult:
        calls.append("save_sources")
        return SourceWriteResult(statuses=[], version="d4e5f6")

    def fake_add_source(source: SourceEntry, **kwargs: object) -> SourceAddResult:
        calls.append("add_source")
        return SourceAddResult(result="added", same=None, statuses=[], version="d4e5f6")

    monkeypatch.setattr(route_module, "save_sources", fake_save_sources)
    monkeypatch.setattr(route_module, "add_source", fake_add_source)
    handlers = make_handlers(
        settings_lock=threading.Lock(),
        registry=SourceRegistry(exclusion_check=search_exclude_violations),
    )
    app = FastAPI()
    register_error_handlers(app)
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    row = {"id": "a", "config": ["/tmp/a/project-index.yaml"]}
    # 実行
    put = client.put("/settings/sources", json={"sources": [row]})
    post = client.post("/settings/sources", json={"source": row})
    # 検証
    assert put.status_code == 400
    assert [error["path"] for error in put.json()["errors"]] == ["expectedVersion"]
    assert post.status_code == 400
    assert [error["path"] for error in post.json()["errors"]] == ["expectedVersion"]
    assert calls == []


def test_build_settings_router_when_unknown_top_level_key(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取得と書き換えの応答に知らないキーの警告を返す（正常系）。"""
    # 準備
    write_files(tmp_path, {"settings.yaml": "mindstella:\n  threads: 3\n" + SETTINGS})
    statuses = [make_status("a", 0, config=("/tmp/a/project-index.yaml",))]

    def fake_save_sources(sources: list[SourceEntry], **kwargs: object) -> SourceWriteResult:
        return SourceWriteResult(statuses=statuses, version="d4e5f6")

    def fake_add_source(source: SourceEntry, **kwargs: object) -> SourceAddResult:
        return SourceAddResult(result="added", same=None, statuses=statuses, version="d4e5f6")

    def fake_patch_source(
        source_id: str, patch: SourcePatch, **kwargs: object
    ) -> SourceWriteResult:
        return SourceWriteResult(statuses=statuses, version="d4e5f6")

    def fake_delete_source(source_id: str, **kwargs: object) -> SourceWriteResult:
        return SourceWriteResult(statuses=statuses, version="d4e5f6")

    monkeypatch.setattr(route_module, "save_sources", fake_save_sources)
    monkeypatch.setattr(route_module, "add_source", fake_add_source)
    monkeypatch.setattr(route_module, "patch_source", fake_patch_source)
    monkeypatch.setattr(route_module, "delete_source", fake_delete_source)
    terminal = make_terminal_config(file=tmp_path / "settings.yaml", unknown_keys=["mindstella"])
    handlers = make_handlers(
        terminal=terminal, settings_lock=threading.Lock(), registry=FakeRegistry(statuses)
    )
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    row = {"id": "a", "config": ["/tmp/a/project-index.yaml"]}
    # 実行
    got = client.get("/settings/sources")
    put = client.put("/settings/sources", json={"expectedVersion": "a1b2c3", "sources": [row]})
    post = client.post("/settings/sources", json={"expectedVersion": "a1b2c3", "source": row})
    patch = client.patch(
        "/settings/sources/a", json={"expectedVersion": "a1b2c3", "source": {"enabled": False}}
    )
    delete = client.delete("/settings/sources/a?expectedVersion=a1b2c3")
    # 検証
    expected = [{"path": "mindstella", "reason": UNKNOWN_KEY_REASON}]
    assert got.json()["warnings"] == expected
    assert put.json()["warnings"] == expected
    assert post.json()["warnings"] == expected
    assert patch.json()["warnings"] == expected
    assert delete.json()["warnings"] == expected


def test_build_settings_router_when_direct_commit(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
) -> None:
    """direct_commit を持つ行だけに directCommit を返す（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {"settings.yaml": SETTINGS + "    direct_commit:\n      scope: [/tmp/work/**]\n"},
    )
    statuses = [
        make_status("a", 0, config=("/tmp/a/project-index.yaml",)),
        make_status("b", 1, config=("/tmp/b/project-index.yaml",)),
    ]
    terminal = make_terminal_config(file=tmp_path / "settings.yaml")
    handlers = make_handlers(terminal=terminal, registry=FakeRegistry(statuses))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.get("/settings/sources")
    # 検証
    rows = response.json()["sources"]
    assert response.status_code == 200
    assert "directCommit" not in rows[0]
    assert rows[1]["directCommit"] == {
        "scope": ["/tmp/work/**"],
        "kinds": {},
        "writeApiKinds": [],
        "writeApiConfig": False,
    }


def test_build_settings_router_when_on_conflict(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
) -> None:
    """衝突したときのスクリプトの指定を返さない（正常系）。"""
    # 準備
    direct_commit = (
        "    direct_commit:\n"
        "      scope: [/tmp/work/**]\n"
        "      on_conflict:\n"
        "        command: [/tmp/bin/notify]\n"
    )
    write_files(tmp_path, {"settings.yaml": SETTINGS + direct_commit})
    statuses = [
        make_status("a", 0, config=("/tmp/a/project-index.yaml",)),
        make_status("b", 1, config=("/tmp/b/project-index.yaml",)),
    ]
    terminal = make_terminal_config(file=tmp_path / "settings.yaml")
    handlers = make_handlers(terminal=terminal, registry=FakeRegistry(statuses))
    app = FastAPI()
    app.state.handlers = handlers
    app.include_router(build_settings_router())
    client = TestClient(app)
    # 実行
    response = client.get("/settings/sources")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert body["sources"][1]["directCommit"]["scope"] == ["/tmp/work/**"]
    assert "onConflict" not in body["sources"][1]["directCommit"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        pytest.param("GET", "/settings/sources", None, id="get"),
        pytest.param("PUT", "/settings/sources", {"sources": []}, id="put"),
        pytest.param(
            "POST",
            "/settings/sources",
            {"source": {"id": "c", "config": ["/tmp/c/project-index.yaml"]}},
            id="post",
        ),
        pytest.param("PATCH", "/settings/sources/a", {"source": {"enabled": False}}, id="patch"),
        pytest.param("DELETE", "/settings/sources/a?expectedVersion=a1b2c3", None, id="delete"),
    ],
)
def test_build_settings_router_when_loading_timeout(
    tmp_path: Path,
    make_handlers: Callable[..., Handlers],
    make_terminal_config: Callable[..., TerminalConfig],
    set_timeouts: Callable[..., None],
    method: str,
    path: str,
    body: YamlObject | None,
) -> None:
    """配信元の読み込みが上限までに終わらなければ 503（異常系）。"""
    # 準備
    settings = tmp_path / "settings.yaml"
    settings.write_text(SETTINGS, encoding="utf-8")
    set_timeouts(source_load_sec=1)
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    app = FastAPI()
    register_error_handlers(app)
    app.state.handlers = make_handlers(
        terminal=make_terminal_config(file=settings), registry=registry
    )
    app.include_router(build_settings_router())
    json = None if body is None else {"expectedVersion": "a1b2c3", **body}
    started = time.monotonic()
    # 実行
    response = TestClient(app).request(method, path, json=json)
    # 検証
    assert time.monotonic() - started < 3
    assert response.status_code == 503
    assert settings.read_text(encoding="utf-8") == SETTINGS
