from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources import registry as registry_module
from project_index.features.sources import reload_rows as reload_rows_module
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import DocumentTable
from project_index.server.error_handlers import register_error_handlers
from project_index.server.routes import read as route_module
from project_index.server.routes.read import build_read_router

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import SimpleNamespace

    from project_index.features.settings.types import SourceEntry, SourceStatus, TerminalConfig
    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers


def _client(handlers: Handlers) -> TestClient:
    """読み取り API のルーターと例外の変換を載せたアプリのテスト用のクライアントを作る。"""
    app = FastAPI()
    register_error_handlers(app)
    app.state.handlers = handlers
    app.include_router(build_read_router())
    return TestClient(app)


def test_build_read_router(make_view_env: Callable[..., SimpleNamespace]) -> None:
    """8 つのルートが応える（正常系）。"""
    # 準備
    env = make_view_env(
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "docs/a.yaml": "id: a\nname: A\n",
            "tmp/a/.mindstella/docs/D-1.md": "# D-1\n",
        },
        decision_folders=["tmp/a"],
    )
    client = _client(env.handlers)
    # 実行
    responses = {
        path: client.get(path)
        for path in [
            "/sources",
            "/sources/sample/config",
            "/sources/sample/docs",
            "/sources/sample/docs/docs/a.yaml",
            "/sources/sample/decisions",
            "/sources/sample/decisions/D-1",
            "/sources/sample/search?q=A",
            "/sources/sample/refs",
        ]
    }
    # 検証
    assert {path: r.status_code for path, r in responses.items()} == dict.fromkeys(responses, 200)
    assert responses["/sources/sample/docs/docs/a.yaml"].json()["value"] == {"id": "a", "name": "A"}
    assert "updatedAt" in responses["/sources/sample/docs/docs/a.yaml"].json()
    assert responses["/sources/sample/decisions"].json()["decisions"] == [
        {"id": "D-1", "folders": 1}
    ]


def test_build_read_router_when_foreground(
    make_view_env: Callable[..., SimpleNamespace], monkeypatch: pytest.MonkeyPatch
) -> None:
    """サービスの処理の間だけ要求の応答中になる（正常系）。"""
    # 準備
    env = make_view_env()
    seen: list[bool] = []
    original = route_module.list_documents

    def recording_list_documents(*args: object, **kwargs: object) -> object:
        seen.append(env.handlers.gate.active)
        return cast("Callable[..., object]", original)(*args, **kwargs)

    monkeypatch.setattr(route_module, "list_documents", recording_list_documents)
    client = _client(env.handlers)
    # 実行
    response = client.get("/sources/sample/docs")
    # 検証
    assert response.status_code == 200
    assert seen == [True]
    assert env.handlers.gate.active is False


def test_build_read_router_when_queries(make_view_env: Callable[..., SimpleNamespace]) -> None:
    """追加したクエリを service に渡す（正常系）。"""
    # 準備
    env = make_view_env(
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "schemas/terms.schema.yaml": "type: object\n",
            "docs/a.yaml": "id: a\nname: A\n",
            "terms.yaml": "terms:\n  - id: term-1\n    name: alpha\n  - id: term-2\n    name: beta\n",
        },
        tables=[
            DocumentTable(
                id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"
            ),
            DocumentTable(
                id="terms",
                paths=["terms.yaml"],
                schema_path="schemas/terms.schema.yaml",
                records="terms",
            ),
        ],
        schemas={"rules": {"type": "object"}, "terms": {"type": "object"}},
    )
    client = _client(env.handlers)
    # 実行
    config = client.get("/sources/sample/config?schemas=true").json()
    documents = client.get("/sources/sample/docs?values=true&common_keys=true").json()
    document = client.get("/sources/sample/docs/terms.yaml?id=term-2").json()
    search = client.get("/sources/sample/search?q=beta").json()
    # 検証
    assert config["schemas"] == {"rules": {"type": "object"}, "terms": {}}
    assert config["diff"] == {"ignore_keys": ["updated"]}
    assert documents["documents"][0]["value"] == {"id": "a", "name": "A"}
    assert "version" in documents["documents"][0]
    assert documents["documents"][0]["commonKeys"] == {"id": "a", "name": "A"}
    assert document["metadata"]["id"] == "term-2"
    assert search["items"][0]["id"] == "term-2"
    assert search["items"][0]["filePath"] == "terms.yaml"


def test_build_read_router_when_include_excluded(
    make_view_env: Callable[..., SimpleNamespace],
) -> None:
    """語での検索に include_excluded を指定する（正常系）。"""
    # 準備
    env = make_view_env(
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "assets/a1.yaml": "id: a1\nname: A1\nstatus: active\nnote: 夕焼け\n",
            "assets/a2.yaml": "id: a2\nname: A2\nstatus: inactive\nnote: 夕焼け\n",
        },
        tables=[
            DocumentTable(
                id="assets",
                paths=["assets/*.yaml"],
                schema_path="schemas/rule.schema.yaml",
                search_exclude={"field": "status", "op": "eq", "values": ["inactive"]},
            )
        ],
    )
    client = _client(env.handlers)
    # 実行
    default = client.get("/sources/sample/search?q=夕焼け").json()
    included = client.get("/sources/sample/search?q=夕焼け&include_excluded=true").json()
    documents = client.get("/sources/sample/docs").json()
    # 検証
    assert default["excludedCount"] == 1
    assert [item["id"] for item in default["items"]] == ["a1"]
    assert [item["excluded"] for item in default["items"]] == [False]
    assert included["excludedCount"] == 0
    assert [item["excluded"] for item in included["items"]] == [False, True]
    assert [item["excluded"] for item in documents["documents"]] == [False, True]


@pytest.mark.parametrize(
    ("path", "missing"),
    [
        pytest.param("/sources/unknown/docs", "source", id="source"),
        pytest.param("/sources/sample/docs?ref=no-such", "ref", id="ref"),
        pytest.param("/sources/sample/docs/no/such.yaml", "doc", id="doc"),
    ],
)
def test_build_read_router_when_not_found(
    make_view_env: Callable[..., SimpleNamespace],
    git_repo: Callable[..., Path],
    path: str,
    missing: str,
) -> None:
    """無い配信元・リビジョン・文書を 404 にする（異常系）。"""
    # 準備（リビジョンを解決できる git の配信元）
    root = git_repo({"docs/a.yaml": "id: a\nname: A\n"}, name="sample")
    env = make_view_env(root=root, is_git=True, repo_root=root)
    client = _client(env.handlers)
    # 実行
    response = client.get(path)
    # 検証
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["missing"] == missing


def test_build_read_router_when_get_file(make_view_env: Callable[..., SimpleNamespace]) -> None:
    """ファイルの中身をヘッダーつきで返却する（正常系）。"""
    # 準備
    env = make_view_env({"docs/a.yaml": "id: a\nname: A\n", "assets/a.png": "PNG-A"})
    client = _client(cast("Handlers", env.handlers))
    # 実行
    found = client.get("/sources/sample/files/assets/a.png")
    missing = client.get("/sources/sample/files/no/such.png")
    # 検証
    assert found.status_code == 200
    assert found.content == b"PNG-A"
    assert found.headers["content-type"] == "image/png"
    assert found.headers["x-content-type-options"] == "nosniff"
    assert found.headers["content-security-policy"] == "sandbox"
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    assert missing.json()["missing"] == "file"


def test_build_read_router_when_include_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
    make_handlers: Callable[..., Handlers],
) -> None:
    """include_loading で読み込みを待たずに返す（正常系）。"""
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
        entered.set()
        release.wait(timeout=10)
        return make_served_source(id=entry.id), make_status(entry.id, index)

    for module in (registry_module, reload_rows_module):
        monkeypatch.setattr(module, "load_source", load_source)
    terminal = make_terminal_config(
        sources=[make_entry("/tmp/slow/project-index.yaml", source_id="slow")]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    entered.wait(timeout=10)
    client = _client(make_handlers(terminal=terminal, registry=registry))
    # 実行
    response = client.get("/sources?include_loading=true")
    release.set()
    worker.join(timeout=10)
    # 検証
    assert response.status_code == 200
    assert response.json()["sources"] == [
        {"id": "slow", "status": "loading", "errors": [], "configVersion": None}
    ]


def test_build_read_router_when_loading_timeout(
    make_handlers: Callable[..., Handlers], set_timeouts: Callable[..., None]
) -> None:
    """配信元の読み込みが上限までに終わらなければ 503（異常系）。"""
    # 準備
    set_timeouts(source_load_sec=1)
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    client = _client(make_handlers(registry=registry))
    started = time.monotonic()
    # 実行
    response = client.get("/sources/sample/docs")
    # 検証
    assert time.monotonic() - started < 3
    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")
    assert "timeouts.source_load_sec" in response.json()["detail"]
