from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import logging
import math
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import httpx
import pytest
from jsonschema.validators import Draft202012Validator

from project_index.features.admin.types import (
    CheckProjectRequest,
    FormatRequest,
    TryConvertRequest,
    WriteNavRequest,
)
from project_index.features.changes.types import ChangesRequest
from project_index.features.describe.types import DescribeRequest
from project_index.features.documents import cache_budget as cache_budget_module
from project_index.features.documents.cache_ledger import CacheLedger
from project_index.features.history import snapshot as snapshot_module
from project_index.features.post_write.judge_pool import JudgePool
from project_index.features.prompt_doc.runtime import DEFAULT_PROMPTS_DIR, PromptSet, load_prompts
from project_index.features.related.types import RelatedRequest
from project_index.features.search.types import MatchWordsRequest, SearchRequest
from project_index.features.sources import registry as registry_module
from project_index.features.write.types import DeleteRequest, WriteRequest
from project_index.server import lifespan as lifespan_module
from project_index.server.app import build_app
from project_index.server.mcp.admin import NoArguments
from project_index.server.mcp.prompt_ids import mcp_prompt_ids
from project_index.server.mcp.result import (
    ADMIN_MCP_SERVER,
    DOCS_INSTRUCTIONS_PROMPT_ID,
    DOCS_MCP_SERVER,
    tool_prompt_id,
)
from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from project_index.shared.runtime import record_periodically
from tests.conftest import contents, dig, load_yaml, objects, strings
from tests.integration.server.conftest import (
    DIRECT_RULE_SCHEMA,
    NOTE_LIST_SCRIPT,
    NOTE_SCHEMA,
    PARSE_STORE,
    RETRY_THREAD,
    SourceSpec,
    direct_commit_config,
    loaded_counts,
    put_git,
    read_parse_store,
    sample_config,
    sample_doc,
    sample_files,
    shared_ref_files,
    started_judges,
    store_logs,
    wait_for,
    wait_judges_gone,
)

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from fastapi import FastAPI
    from pydantic import BaseModel

    from project_index.features.settings.types import SourceEntry
    from project_index.shared.json_types import YamlObject
    from tests.integration.server.conftest import (
        LoadHook,
        LoadingServerEnv,
        LoadResult,
        ServerEnv,
        ServerRun,
        TimeOutGit,
        ToolResult,
    )


BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"
TOOL_NAMES = [
    "delete_docs",
    "describe",
    "list_changes",
    "list_match_words",
    "search_docs",
    "trace_related",
    "write_docs",
]
ADMIN_TOOL_NAMES = [
    "check_project",
    "reload",
    "restart",
    "status",
    "try_convert",
    "update",
    "write_nav",
]
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
INITIALIZE: YamlObject = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "integration-test", "version": "0"},
    },
}
LOCAL_CONFIG_ROWS = (
    "  - id: sample\n"
    "    paths: [alt/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "  - id: extra\n"
    "    paths: [extra/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
)
NO_SCRIPT_EXTRA = (
    "    converter: md\nconverters:\n  - id: md\n    run: [python3, scripts/missing.py]\n"
)
FILES_SCHEMA = Path(__file__).parents[3] / "templates" / "files.schema.yaml"
LISTEN_STATE = "0A"
TCP_TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
LOOPBACK_V4 = "0100007F"
# どの文書にも当たらない `auto` の条件のタブ `none` を持つ nav
NONE_NAV = (
    "nav:\n"
    "  tabs:\n"
    "    - title: none\n"
    "      items:\n"
    "        - auto: {filter: {field: tags, op: eq, values: [none]}}\n"
)
# 文書の MCP の instructions の字数の上限
INSTRUCTIONS_MAX_CHARS = 4096
# instructions が持つ見出し（使用する場面・grep と Read が向く場面・ツールの順序・タグの付け方）
INSTRUCTIONS_HEADERS = ("使用する場面:", "grep・Read が向く場面:", "使用方法:", "タグ:")
# 使う場面の一覧の上限を超える配信元の数と、1 行目の字数
SOURCE_GUIDE_COUNT = 30
SOURCE_GUIDE_WHEN_CHARS = 200
# 裏の確認の後の反映を待つ上限の秒数と、問い合わせ直す間隔
REFRESH_WAIT_SEC = 60
REFRESH_POLL_SEC = 0.5
# 文に置かない言い回し
FORBIDDEN_WORDS = ("MUST", "必ず", "禁止")
# 読み込み中の要求が答えないことを確かめる間と、読み終えた後に答えを待つ上限
LOADING_HOLD_SEC = 1
LOADING_REQUEST_SEC = 30
# JSON の本文で非 ASCII の文字をエスケープした \uXXXX（U+0080 以上）
NON_ASCII_ESCAPE = re.compile(r"\\u(?!00[0-7][0-9a-fA-F])")
# ツールの名前 → 引数のスキーマの元の要求のモデル
DOCS_TOOL_MODELS: dict[str, type[BaseModel]] = {
    "search_docs": SearchRequest,
    "describe": DescribeRequest,
    "list_changes": ChangesRequest,
    "trace_related": RelatedRequest,
    "write_docs": WriteRequest,
    "delete_docs": DeleteRequest,
    "list_match_words": MatchWordsRequest,
}
ADMIN_TOOL_MODELS: dict[str, type[BaseModel]] = {
    "status": FormatRequest,
    "reload": FormatRequest,
    "restart": NoArguments,
    "update": NoArguments,
    "check_project": CheckProjectRequest,
    "try_convert": TryConvertRequest,
    "write_nav": WriteNavRequest,
}


def _kind_row(kind: str) -> str:
    """`sample` のスキーマで `{kind}/*.yaml` を読む文書の種類の行を作る。"""
    return f"  - id: {kind}\n    paths: [{kind}/*.yaml]\n    schema: schemas/sample.schema.yaml\n"


def _tool_data(result: YamlObject) -> YamlObject:
    """ツールの結果の本文を JSON として読む（本文は JSON のオブジェクト）。"""
    return cast(
        "YamlObject",
        json.loads(
            "".join(str(dig(part, "text")) for part in as_yaml_list(dig(result, "content")))
        ),
    )


def _listening_addresses(port: int) -> set[str]:
    """ポートで待ち受けているローカルアドレス（16 進）を /proc から集める。"""
    found: set[str] = set()
    for table in TCP_TABLES:
        for line in Path(table).read_text(encoding="utf-8").splitlines()[1:]:
            columns = line.split()
            address, local_port = columns[1].split(":")
            if columns[3] == LISTEN_STATE and int(local_port, 16) == port:
                found.add(address)
    return found


def _descriptions(response: httpx.Response) -> dict[str, str]:
    """`tools/list` の応答をツールの名前 → description にする。"""
    return {tool["name"]: tool["description"] for tool in response.json()["result"]["tools"]}


def _argument_keys(response: httpx.Response) -> dict[str, list[str]]:
    """`tools/list` の応答をツールの名前 → 引数のスキーマのキーにする。"""
    return {
        tool["name"]: sorted(tool["inputSchema"].get("properties", {}))
        for tool in response.json()["result"]["tools"]
    }


def _model_keys(models: dict[str, type[BaseModel]]) -> dict[str, list[str]]:
    """ツールの名前 → 要求のモデルのフィールド（別名があれば別名）にする。"""
    return {
        name: sorted(info.alias or key for key, info in model.model_fields.items())
        for name, model in models.items()
    }


def _rendered(prompts: PromptSet, server: str, names: dict[str, type[BaseModel]]) -> dict[str, str]:
    """プロンプトの YAML を描画した、ツールの名前 → description を返す。"""
    return {name: prompts.render(tool_prompt_id(server, name)) for name in names}


def _mcp(port: int, path: str, payload: YamlObject) -> httpx.Response:
    """MCP の JSON-RPC を 1 つ送る。"""
    return httpx.post(
        f"http://127.0.0.1:{port}{path}", headers=MCP_HEADERS, json=payload, timeout=10
    )


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_builtin_clone: Callable[[], Path],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """端末の設定の 2 つの配信元を配信し始める（正常系）。"""
    # 準備
    make_builtin_clone()
    sample = make_source("sample")
    notes = make_source("notes", git=False)
    settings = write_settings(sample, notes)
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    sample_docs = httpx.get(f"http://127.0.0.1:{port}/sources/sample/docs", timeout=10)
    notes_docs = httpx.get(f"http://127.0.0.1:{port}/sources/notes/docs", timeout=10)
    tools = _mcp(port, "/mcp/", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    admin = _mcp(port, "/_admin/mcp/", INITIALIZE)
    admin_tools = _mcp(port, "/_admin/mcp/", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    session_start = httpx.post(
        f"http://127.0.0.1:{port}/_admin/session-start",
        json={"session_id": "s1", "reason": "startup"},
        timeout=10,
    )
    addresses = _listening_addresses(port)
    process.terminate()
    process.wait(timeout=15)
    output = process.stdout.read() if process.stdout else ""
    # 検証
    assert addresses == {LOOPBACK_V4}
    assert sample_docs.status_code == 200
    assert notes_docs.status_code == 200
    assert sorted(tool["name"] for tool in tools.json()["result"]["tools"]) == TOOL_NAMES
    assert admin.status_code == 200
    assert admin.json()["result"]["serverInfo"]
    assert (
        sorted(tool["name"] for tool in admin_tools.json()["result"]["tools"]) == ADMIN_TOOL_NAMES
    )
    assert session_start.status_code == 200
    assert session_start.json() == {"forgotten": False}
    assert f"http://127.0.0.1:{port}/" in output
    assert "sample" in output
    assert "notes" in output
    assert "project-index（組み込み）" in output


def test_normal_when_mcp_path_without_slash(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """スラッシュ無しの /mcp・/_admin/mcp への POST に、リダイレクトを挟まずに MCP が応える（正常系）。"""
    # 準備
    settings = write_settings(make_source("sample"))
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    docs = _mcp(port, "/mcp", INITIALIZE)
    admin = _mcp(port, "/_admin/mcp", INITIALIZE)
    docs_slash = _mcp(port, "/mcp/", INITIALIZE)
    admin_slash = _mcp(port, "/_admin/mcp/", INITIALIZE)
    process.terminate()
    process.wait(timeout=15)
    # 検証
    assert docs.status_code == 200
    assert docs.json()["result"]["serverInfo"]
    assert admin.status_code == 200
    assert admin.json()["result"]["serverInfo"]
    assert docs_slash.status_code == 200
    assert admin_slash.status_code == 200


def test_normal_when_configs_merged(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """config の複数の YAML を上から順にマージする（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(description="基本の説明"),
            "project-index.local.yaml": (
                "name: sample\ndescription: 上書きの説明\ndocuments:\n" + LOCAL_CONFIG_ROWS
            ),
            "alt/doc-9.yaml": "id: doc-9\nname: 別の置き場の文書\n",
            "extra/doc-x.yaml": "id: doc-x\nname: 追加した行の文書\n",
        }
    )
    source = make_source(
        "sample", files, config_names=("project-index.yaml", "project-index.local.yaml")
    )
    env = make_server(source)
    # 実行
    described = env.call("describe", cwd=str(source.folder))
    overridden = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["sample"]},
        view="ids",
        format="json",
    )
    added = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["extra"]},
        view="ids",
        format="json",
    )
    # 検証
    assert "上書きの説明" in described.text
    assert "基本の説明" not in described.text
    assert [dig(item, "id") for item in as_yaml_list(dig(overridden.data, "items"))] == ["doc-9"]
    assert [dig(item, "id") for item in as_yaml_list(dig(added.data, "items"))] == ["doc-x"]


def test_normal_when_config_version_old(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """古いバージョンの設定の配信元も配信し、警告を残す（正常系）。"""
    # 準備
    config = sample_config_text(name="old", version="0")
    old = make_source("old", sample_file_set(**{"project-index.yaml": config}))
    caplog.set_level(logging.WARNING)
    # 実行
    env = make_server(old)
    response = env.client.get("/sources/old/docs")
    # 検証
    warnings = [record.getMessage() for record in caplog.records if "old" in record.getMessage()]
    assert response.status_code == 200
    assert any("0" in message and "3" in message for message in warnings)


def test_normal_when_source_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """設定がスキーマに違反する配信元と、スクリプトを実行できない配信元を外して配信する（正常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    noscript_config = sample_config_text(NO_SCRIPT_EXTRA, name="noscript")
    noscript = make_source("noscript", sample_file_set(**{"project-index.yaml": noscript_config}))
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(sample, broken, noscript)
    # 検証
    logs = caplog.text
    assert env.client.get("/sources/broken/docs").status_code == 404
    assert env.client.get("/sources/noscript/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert env.call("describe", cwd=str(sample.folder)).is_error is False
    assert "broken: documents[0].paths: 必須のキーが無い" in logs
    assert "noscript: converters[0]" in logs
    assert "scripts/missing.py" in logs
    assert env.client.post("/_admin/mcp/", headers=MCP_HEADERS, json=INITIALIZE).status_code == 200


def test_normal_when_schema_from_other_source(
    make_source: Callable[..., SourceSpec],
    make_schemas_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    ref_config_text: Callable[..., str],
) -> None:
    """参照先の配信元が検証で外れていても、ほかの配信元のリビジョンのスキーマで参照する側の配信元を組み立てる（正常系）。"""
    # 準備
    schemas = make_schemas_source({}, config="name: schemas\ndocuments:\n  - id: note\n")
    sample = make_source(
        "sample",
        {
            "project-index.yaml": ref_config_text(
                "sample",
                [{"source": "schemas", "path": "schemas/note.schema.yaml", "ref": "v1"}],
            ),
            "notes/a.yaml": "id: a\nname: A\n",
        },
        git=False,
    )
    # 実行
    env = make_server(sample, schemas)
    # 検証
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert env.client.get("/sources/schemas/docs").status_code == 404
    result = env.call(
        "describe", cwd=str(sample.folder), source="sample", kind="note", format="json"
    )
    assert dig(result.data, "schema", "title") == "note"


def test_normal_when_metadata_out_of_sync(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """metadata の列の欠けと管理用の YAML のずれがあっても配信し、件数を警告のログに残す（正常系）。"""
    # 準備
    rows = (
        "    metadata:\n"
        "      name: title\n"
        "  - id: src\n"
        "    paths: [src/files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
        # 行 `src` の `a.py` と同じファイルを文書にする行
        "  - id: py\n"
        "    paths: [src/a.py]\n"
        "    schema: schemas/files.schema.yaml\n"
    )
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(rows),
            "schemas/files.schema.yaml": FILES_SCHEMA.read_text(encoding="utf-8"),
            # `tags` が配列でない、型に合わない共通のキーを持つ文書（配信から除外しない）
            "docs/doc-1.yaml": "id: doc-1\nname: 文書 1\ntitle: 文書 1\ntags: x\n",
            "docs/doc-2.yaml": "id: doc-2\nname: 文書 2\n",
            # `docs/doc-1.yaml` と ID が重なり、配信から除外する文書
            "docs/doc-3.yaml": "id: doc-1\nname: 文書 3\ntitle: 文書 3\n",
            "src/files.yaml": (
                "files:\n"
                "  - path: a.py\n"
                "    related:\n"
                "      - {to: src/z.py, type: tests}\n"
                "  - path: c.py\n"
            ),
            "src/a.py": "a = 1\n",
            "src/d.py": "d = 4\n",
            "src/sub/e.py": "e = 5\n",
        }
    )
    sample = make_source("sample", files)
    clean = make_source(
        "clean", sample_file_set(**{"project-index.yaml": sample_config_text(name="clean")})
    )
    caplog.set_level(logging.WARNING)
    # 実行
    env = make_server(sample, clean)
    env.wait_background()
    # 検証
    warnings = [record.getMessage() for record in caplog.records]
    sample_warnings = [message for message in warnings if message.startswith("sample:")]
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert len(sample_warnings) == 7
    assert any("metadata の列の欠け 1 件" in m and "name（title）" in m for m in sample_warnings)
    assert any(
        "管理用の YAML に無いファイル 2 件" in m and "src/d.py" in m and "src/sub/e.py" in m
        for m in sample_warnings
    )
    assert any("ファイルが無い行 1 件" in m and "c.py" in m for m in sample_warnings)
    assert any(
        "どの文書にも該当しない関連 1 件" in m and "src: src/a.py: src/z.py" in m
        for m in sample_warnings
    )
    assert any(
        "2 つ以上の行が文書にするファイル 1 件" in m and "src/a.py: src・py" in m
        for m in sample_warnings
    )
    assert (
        "sample: ID が重なる文書 1 件: doc-1: sample（docs/doc-1.yaml）・sample（docs/doc-3.yaml）"
        in sample_warnings
    )
    assert "sample: 型に合わない共通のキー 1 件: sample: doc-1: tags（str）" in sample_warnings
    assert not any("src: src/files.yaml" in m for m in sample_warnings)
    assert [message for message in warnings if message.startswith("clean:")] == []


def test_normal_when_source_config_legacy(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """前の形式の配信元を外して配信し、違反と移し替えの案内をエラーログに残す（正常系）。"""
    # 準備
    sample = make_source("sample")
    legacy_config = (
        'version: "1"\n'
        "name: legacy\n"
        "tags: tags.yaml\n"
        "documents:\n"
        "  - id: notes\n"
        "    paths: [docs/*.md]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    type: markdown\n"
        "  - id: rules\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    type: yaml\n"
        "    metadata:\n"
        "      name: {type: ref, field: title}\n"
        "    defaults:\n"
        "      - paths: [docs/**]\n"
        "        tags: [doc]\n"
    )
    legacy = make_source(
        "legacy", {"project-index.yaml": legacy_config, "tags.yaml": "python: Python の規約\n"}
    )
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(sample, legacy)
    # 検証
    logs = caplog.text
    assert env.client.get("/sources/legacy/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert "legacy: tags" in logs
    assert "legacy: documents[0].type" in logs
    assert "legacy: documents[1].type" in logs
    assert "legacy: documents[1].defaults" in logs
    assert "legacy: documents[1].metadata.name" in logs
    assert "project-index migrate --source" in logs


def test_error_when_terminal_config_invalid(
    tmp_path: Path,
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
) -> None:
    """端末の設定がスキーマに違反すると待ち受けずに終わる（異常系）。"""
    # 準備
    settings = tmp_path / "settings.yaml"
    settings.write_text(
        'version: "1"\nclone: /tmp/clone\nport: "not-a-number"\nlog_level: VERBOSE\n'
        "sources:\n  - id: a\n    enable: false\n",
        encoding="utf-8",
    )
    port = free_port()
    # 実行
    invalid = start_serve(settings, port)
    invalid_code = invalid.wait(timeout=30)
    invalid_error = invalid.stderr.read() if invalid.stderr else ""
    missing_file = tmp_path / "no-such-settings.yaml"
    missing = start_serve(missing_file, port)
    missing_code = missing.wait(timeout=30)
    missing_error = missing.stderr.read() if missing.stderr else ""
    # 検証
    assert invalid_code == 2
    assert f"{settings}: sources[0].config" in invalid_error
    assert f"{settings}: port" in invalid_error
    assert f"{settings}: sources[0].enable" in invalid_error
    assert f"{settings}: log_level" in invalid_error
    assert missing_code == 2
    assert str(missing_file) in missing_error
    assert _listening_addresses(port) == set()


def _json_lines(text: str) -> list[dict[str, str]]:
    """空でない行を 1 行ずつ JSON として解釈する（解釈できなければ例外）。"""
    return [
        {str(key): str(value) for key, value in json.loads(line).items()}
        for line in text.splitlines()
        if line.strip()
    ]


def test_normal_when_logging_json_lines(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    tmp_path: Path,
) -> None:
    """警告のログとエラーログを、1 行 1 JSON で標準エラーと project-index.log に記載する（正常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    settings = write_settings(sample, broken, extra="prot: 1")
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    sample_docs = httpx.get(f"http://127.0.0.1:{port}/sources/sample/docs", timeout=10)
    process.terminate()
    process.wait(timeout=15)
    error = process.stderr.read() if process.stderr else ""
    file_text = (tmp_path / "state" / "logs" / "project-index.log").read_text(encoding="utf-8")
    # 検証
    file_lines = _json_lines(file_text)
    error_lines = _json_lines(error)
    assert all({"ts", "level", "name", "msg"} <= set(line) for line in file_lines + error_lines)
    warnings = [line for line in file_lines if line["level"] == "WARNING" and "prot" in line["msg"]]
    assert warnings
    assert str(settings) in warnings[0]["msg"]
    # 日本語はエスケープせずに出力する（json.loads の前の本文で確認する。制御文字の \\u00XX は除く）
    for raw in (file_text, error):
        assert "端末の設定に project-index が知らないキーがある" in raw
        assert NON_ASCII_ESCAPE.search(raw) is None
    assert any(
        line["level"] == "ERROR" and "broken: documents[0].paths:" in line["msg"]
        for line in file_lines
    )
    assert sample_docs.status_code == 200


def test_normal_when_log_level_set(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    tmp_path: Path,
) -> None:
    """ログのレベルを PROJECT_INDEX_LOG_LEVEL と端末の設定の log_level の順で決める（正常系）。"""
    # 準備
    sample = make_source("sample")
    settings = write_settings(sample, extra="log_level: ERROR\nprot: 1")
    port = free_port()
    process = start_serve(settings, port, extra_env={"PROJECT_INDEX_LOG_LEVEL": "WARNING"})
    wait_until_serving(process, port)
    # 実行
    sample_docs = httpx.get(f"http://127.0.0.1:{port}/sources/sample/docs", timeout=10)
    process.terminate()
    process.wait(timeout=15)
    file_text = (tmp_path / "state" / "logs" / "project-index.log").read_text(encoding="utf-8")
    # 検証
    file_lines = _json_lines(file_text)
    assert any(line["level"] == "WARNING" and "prot" in line["msg"] for line in file_lines)
    assert all(line["level"] != "INFO" for line in file_lines)
    assert sample_docs.status_code == 200


def test_error_when_port_in_use(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
) -> None:
    """ポートで待ち受けられないと終わる（異常系）。"""
    # 準備
    settings = write_settings(make_source("sample"))
    port = free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", port))
        occupied.listen()
        # 実行
        process = start_serve(settings, port)
        code = process.wait(timeout=30)
        error = process.stderr.read() if process.stderr else ""
    # 検証
    assert code == 3
    assert str(port) in error
    assert "PROJECT_INDEX_PORT" in error


def test_normal_when_config_read_from_default_ref(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """クローン本体が別のブランチでも、default_ref の設定とスキーマで配信元を組み立てる（正常系）。"""
    # 準備
    sample = make_source("sample")
    run_git(sample.folder, "branch", "master")
    commit_all(sample.folder, {"project-index.yaml": sample_config_text(_kind_row("kind_a"))})
    run_git(sample.folder, "checkout", "master")
    worktree = sample.folder / ".claude" / "worktrees" / "develop"
    run_git(sample.folder, "worktree", "add", str(worktree), "develop")
    notes_files = sample_file_set(
        **{"project-index.yaml": sample_config_text(_kind_row("kind_n"), name="notes")}
    )
    notes = make_source("notes", notes_files, git=False, scope_read=[sample.folder])
    port = free_port()
    process = start_serve(write_settings(sample, notes), port)
    wait_until_serving(process, port)
    cwd = str(sample.folder)
    # 実行
    with httpx.Client(timeout=15) as client:
        first = _tool_data(
            call_tool(client, port, "/mcp/", "describe", cwd=cwd, source="sample", format="json")
        )
        commit_all(
            worktree,
            {"project-index.yaml": sample_config_text(_kind_row("kind_a") + _kind_row("kind_b"))},
        )
        second = _tool_data(
            call_tool(client, port, "/mcp/", "describe", cwd=cwd, source="sample", format="json")
        )
        disk = _tool_data(
            call_tool(client, port, "/mcp/", "describe", cwd=cwd, source="notes", format="json")
        )
    # 検証
    assert "kind_a" in {str(dig(kind, "id")) for kind in as_yaml_list(dig(first, "kinds"))}
    assert {"kind_a", "kind_b"} <= {
        str(dig(kind, "id")) for kind in as_yaml_list(dig(second, "kinds"))
    }
    assert str(worktree) in {
        str(dig(item, "path")) for item in as_yaml_list(dig(first, "worktrees"))
    }
    assert "kind_n" in {str(dig(kind, "id")) for kind in as_yaml_list(dig(disk, "kinds"))}


def test_normal_when_alias_and_nav_warned(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    alias_file_set: Callable[..., dict[str, str]],
) -> None:
    """エイリアスのキーの違反と 0 件に当たる nav の条件を警告のログに出し、配信を始める（正常系）。"""
    # 準備
    sample = make_source("sample", alias_file_set(NONE_NAV, broken=True))
    port = free_port()
    process = start_serve(write_settings(sample), port)
    wait_until_serving(process, port)
    cwd = str(sample.folder)
    # 実行
    with httpx.Client(timeout=15) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
        found = _tool_data(
            call_tool(
                client, port, "/mcp/", "search_docs", cwd=cwd, term="壊れた用語", format="json"
            )
        )
        words = _tool_data(
            call_tool(
                client, port, "/mcp/", "list_match_words", source="sample", cwd=cwd, format="json"
            )
        )
    process.terminate()
    process.wait(timeout=15)
    logs = process.stderr.read() if process.stderr else ""
    # 検証
    assert "terms/broken.yaml" in logs
    assert "文字列か文字列の並び" in logs
    assert "none" in logs
    sources = {
        str(dig(item, "id")): as_yaml_object(item)
        for item in as_yaml_list(dig(status, "structuredContent", "sources"))
    }
    assert sources["sample"]["status"] == "serving"
    assert not found.get("items")
    assert "壊れた用語" not in {
        str(dig(item, "word")) for item in as_yaml_list(dig(words, "words"))
    }


def test_normal_when_mcp_text_from_prompts(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """文書の MCP の instructions と 2 つの MCP のツールの description をプロンプトの YAML から描画して返す（正常系）。"""
    # 準備
    port = free_port()
    process = start_serve(write_settings(make_source("sample")), port)
    wait_until_serving(process, port)
    prompts = load_prompts(DEFAULT_PROMPTS_DIR, required=mcp_prompt_ids())
    # 実行
    initialized = _mcp(port, "/mcp/", INITIALIZE)
    tools = _mcp(port, "/mcp/", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    admin_tools = _mcp(port, "/_admin/mcp/", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    process.terminate()
    process.wait(timeout=15)
    # 検証
    instructions = initialized.json()["result"]["instructions"]
    texts = [instructions, *_descriptions(tools).values(), *_descriptions(admin_tools).values()]
    assert instructions == prompts.render(DOCS_INSTRUCTIONS_PROMPT_ID)
    assert [header for header in INSTRUCTIONS_HEADERS if header not in instructions] == []
    assert len(instructions) <= INSTRUCTIONS_MAX_CHARS
    assert _descriptions(tools) == _rendered(prompts, DOCS_MCP_SERVER, DOCS_TOOL_MODELS)
    assert _descriptions(admin_tools) == _rendered(prompts, ADMIN_MCP_SERVER, ADMIN_TOOL_MODELS)
    assert [text for text in texts if any(word in text for word in FORBIDDEN_WORDS)] == []
    assert _argument_keys(tools) == _model_keys(DOCS_TOOL_MODELS)
    assert _argument_keys(admin_tools) == _model_keys(ADMIN_TOOL_MODELS)


def _when_line(*lines: str) -> str:
    """配信元の設定の `when` の行を作る。"""
    return "when:\n" + "".join(f"  - {line}\n" for line in lines)


def _instructions(port: int) -> str:
    """新しい接続の `initialize` で instructions を受け取る。"""
    response = _mcp(port, "/mcp/", INITIALIZE)
    text: str = response.json()["result"]["instructions"]
    return text


def _wait_loaded(call_tool: Callable[..., YamlObject], port: int, cwd: str) -> None:
    """全ての行の読み込みを待つ（作業範囲の外の一覧は全ての行を待つ）。"""
    with httpx.Client(timeout=LOADING_REQUEST_SEC) as client:
        call_tool(client, port, "/mcp/", "describe", cwd=cwd, outside_scope=True)


def test_normal_when_source_guide_listed(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """instructions に配信元と使う場面の一覧を加える（正常系）。"""
    # 準備
    other = make_source(
        "other",
        sample_file_set(
            **{
                "project-index.yaml": sample_config_text(
                    _when_line("別の配信元を引くとき"), name="other"
                )
            }
        ),
    )
    sample = make_source(
        "sample",
        sample_file_set(
            **{
                "project-index.yaml": sample_config_text(
                    _when_line("規約を確かめるとき", "設計書を書く前")
                )
            }
        ),
    )
    old = make_source(
        "old", sample_file_set(**{"project-index.yaml": sample_config_text(name="old")})
    )
    port = free_port()
    process = start_serve(write_settings(other, sample, old), port)
    wait_until_serving(process, port)
    _wait_loaded(call_tool, port, str(sample.folder))
    # 実行
    instructions = _instructions(port)
    # 検証
    assert "`other`: 別の配信元を引くとき" in instructions
    assert "`sample`: 規約を確かめるとき" in instructions
    assert instructions.index("`other`") < instructions.index("`sample`")
    assert "設計書を書く前" not in instructions
    assert "`old`" not in instructions
    assert len(instructions) <= INSTRUCTIONS_MAX_CHARS


def test_normal_when_source_guide_exceeds_limit(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """一覧を加えると 4,096 字を超えるときは、端末の設定の順に収まる配信元まで載せる（正常系）。"""
    # 準備
    ids = [f"src{index:02d}" for index in range(1, SOURCE_GUIDE_COUNT + 1)]
    specs = [
        make_source(
            source_id,
            sample_file_set(
                **{
                    "project-index.yaml": sample_config_text(
                        _when_line("あ" * SOURCE_GUIDE_WHEN_CHARS), name=source_id
                    )
                }
            ),
            git=False,
        )
        for source_id in ids
    ]
    port = free_port()
    process = start_serve(write_settings(*specs), port)
    wait_until_serving(process, port)
    _wait_loaded(call_tool, port, str(specs[0].folder))
    # 実行
    instructions = _instructions(port)
    # 検証
    listed = re.findall(r"`(src\d{2})`", instructions)
    assert len(instructions) <= INSTRUCTIONS_MAX_CHARS
    assert 0 < len(listed) < SOURCE_GUIDE_COUNT
    assert listed == ids[: len(listed)]
    assert f"{SOURCE_GUIDE_COUNT - len(listed)} 件" in instructions
    assert "describe(outside_scope: true)" in instructions
    assert "作業場所から使用できる配信元と作業範囲の外で参照できる配信元" in instructions


def test_normal_when_source_guide_changed_before_connect(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    commit_all: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """default_ref に when の書き換えを commit した後の新しい接続が、書き換えた when を返す（正常系）。

    `initialize` が待たずに応答することは、単体テスト `test_docs_instructions` が確かめる。
    """
    # 準備
    sample = make_source(
        "sample",
        sample_file_set(**{"project-index.yaml": sample_config_text(_when_line("前の使う場面"))}),
    )
    port = free_port()
    process = start_serve(write_settings(sample), port)
    wait_until_serving(process, port)
    cwd = str(sample.folder)
    _wait_loaded(call_tool, port, cwd)
    before = _instructions(port)
    commit_all(
        sample.folder, {"project-index.yaml": sample_config_text(_when_line("後の使う場面"))}
    )
    # 実行
    first = _instructions(port)
    deadline = time.monotonic() + REFRESH_WAIT_SEC
    after = first
    while "`sample`: 後の使う場面" not in after and time.monotonic() < deadline:
        time.sleep(REFRESH_POLL_SEC)
        after = _instructions(port)
    with httpx.Client(timeout=LOADING_REQUEST_SEC) as client:
        listed = _tool_data(call_tool(client, port, "/mcp/", "describe", cwd=cwd, format="json"))
    # 検証
    assert "`sample`: 前の使う場面" in before
    assert "`sample`: 後の使う場面" in after
    assert [dig(item, "when") for item in as_yaml_list(dig(listed, "sources"))] == [
        ["後の使う場面"]
    ]
    assert process.poll() is None


def test_error_when_prompt_invalid(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """プロンプトの YAML がスキーマに違反すると待ち受けずに終わる（異常系）。"""
    # 準備
    prompts = tmp_path / "prompts"
    shutil.copytree(DEFAULT_PROMPTS_DIR, prompts)
    broken = prompts / "mcp" / DOCS_MCP_SERVER / "tools" / "search-docs.yaml"
    value = load_yaml(broken.read_text(encoding="utf-8"))
    del value["kind"]
    broken.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PROJECT_INDEX_PROMPTS_DIR", str(prompts))
    settings = write_settings(make_source("sample"))
    port = free_port()
    # 実行
    process = start_serve(settings, port)
    code = process.wait(timeout=30)
    error = process.stderr.read() if process.stderr else ""
    # 検証
    assert code == 4
    assert _listening_addresses(port) == set()
    assert str(broken) in error
    assert "kind" in error


def test_error_when_timeout_combination_invalid(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
) -> None:
    """`timeouts` の、ほかのキーを使用した範囲を満たさないと、関係する 2 つのキーと値を出して待ち受けずに終わる（異常系）。"""
    # 準備
    settings = write_settings(
        make_source("sample"),
        extra="timeouts: {docs_mcp_response_sec: 48, write_api_response_sec: 30}\n",
    )
    port = free_port()
    # 実行
    process = start_serve(settings, port)
    code = process.wait(timeout=30)
    error = process.stderr.read() if process.stderr else ""
    # 検証
    assert code == 2
    assert _listening_addresses(port) == set()
    assert "timeouts.docs_mcp_write_deadline_sec" in error
    assert "60 秒は、timeouts.docs_mcp_response_sec（48 秒）から求めた上限の 32 秒" in error
    assert "timeouts.source_load_sec" in error
    assert "50 秒は、timeouts.docs_mcp_response_sec（48 秒）から求めた上限の 22 秒" in error
    assert "timeouts.write_api_write_deadline_sec" in error
    assert "54 秒は、timeouts.write_api_response_sec（30 秒）から求めた上限の 14 秒" in error


def test_normal_when_requested_while_loading(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    serve_in_thread: Callable[[FastAPI, int], None],
    free_port: Callable[[], int],
) -> None:
    """配信元を読む前に待ち受け、読む間に届いた要求は読み終えてから答える（正常系）。"""
    # 準備
    loading = make_loading_server(make_source("sample"))
    port = free_port()
    # 判定の子プロセスは 1 つのイベントループでのみ使用できるため、待ち受けるアプリの分を別に作る
    handlers = dataclasses.replace(loading.env.handlers, judges=JudgePool())
    serve_in_thread(build_app(handlers), port)
    responses: dict[str, httpx.Response] = {}

    def request_docs() -> None:
        responses["docs"] = httpx.get(
            f"http://127.0.0.1:{port}/sources/sample/docs", timeout=LOADING_REQUEST_SEC
        )

    # 実行
    with socket.create_connection(("127.0.0.1", port), timeout=10):
        connected = True
    docs_thread = threading.Thread(target=request_docs)
    docs_thread.start()
    docs_thread.join(timeout=LOADING_HOLD_SEC)
    answered_before = "docs" in responses
    loading.finish()
    docs_thread.join(timeout=LOADING_REQUEST_SEC)
    # 検証
    assert connected
    assert answered_before is False
    assert responses["docs"].status_code == 200
    assert [item["id"] for item in responses["docs"].json()["documents"]] == ["doc-1", "doc-2"]


def test_normal_when_other_source_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """読み込み済みの配信元への要求は、他の配信元の読み込みを待たない（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes")
    loading = make_loading_server(sample, notes, blocked=("notes",))
    env = loading.env
    results: dict[str, ToolResult] = {}

    def search_notes() -> None:
        results["notes"] = env.call("search_docs", cwd=str(notes.folder), source="notes")

    # 実行
    found = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    docs = env.client.get("/sources/sample/docs")
    notes_thread = threading.Thread(target=search_notes)
    notes_thread.start()
    notes_thread.join(timeout=LOADING_HOLD_SEC)
    answered_before = "notes" in results
    status = env.call_admin("status", format="json")
    loading.finish()
    notes_thread.join(timeout=LOADING_REQUEST_SEC)
    # 検証
    assert not found.is_error
    assert "doc-1" in found.text
    assert docs.status_code == 200
    assert answered_before is False
    assert status.data["loading"] is True
    assert not results["notes"].is_error
    assert results["notes"].text.startswith("notes: ")


def test_normal_when_requested_source_loaded_first(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """待っている要求が指す配信元を、端末の設定の順より先に読み込む（正常系）。"""
    # 準備
    # 同時に読み込む行の数を 1 にし、a の行で並列の枠を埋める
    monkeypatch.setattr(registry_module, "LOAD_WORKERS", 1)
    a, b, c = (make_source(source_id) for source_id in ("a", "b", "c"))
    loading = make_loading_server(a, b, c, blocked=("a",), held=("b",))
    env = loading.env
    results: dict[str, ToolResult] = {}
    loaded: list[str] = []

    def search_c() -> None:
        results["c"] = env.call("search_docs", cwd=str(c.folder), source="c")
        # c の答えが届いた時点で読み込みを終えていた配信元
        loaded.extend(loading.loaded)

    # 実行
    c_thread = threading.Thread(target=search_c)
    c_thread.start()
    received = loading.waiting.wait(timeout=LOADING_REQUEST_SEC)
    loading.release.set()
    c_thread.join(timeout=LOADING_REQUEST_SEC)
    loading.finish()
    # 検証
    assert received
    assert loading.order == ["a", "c", "b"]
    assert not results["c"].is_error
    assert results["c"].text.startswith("c: ")
    assert loaded == ["a", "c"]


def test_normal_when_slow_source_not_blocking(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """読み込みの遅い行が止まっていても、後ろの行を並列に読み込んで配信する（正常系）。"""
    # 準備
    slow = make_source("slow")
    sample = make_source("sample")
    loading = make_loading_server(slow, sample, blocked=("slow",))
    env = loading.env
    # 実行
    found = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    before = env.call_admin("status", format="json")
    loading.finish()
    after = env.call_admin("status", format="json")
    # 検証
    assert not found.is_error
    assert "doc-1" in found.text
    assert before.data["loading"] is True
    assert after.data["loading"] is False
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(dig(after.data, "sources"))
    ] == [
        ("slow", "serving"),
        ("sample", "serving"),
    ]


def test_error_when_source_load_failed(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """読み込みが例外で止まった行を配信せず、残りの行を読み込み続ける（異常系）。"""
    # 準備
    broken = make_source("broken")
    sample = make_source("sample")
    caplog.set_level(logging.ERROR)
    loading = make_loading_server(broken, sample, blocked=(), failing=("broken",))
    env = loading.env
    # 実行
    failed = env.call("search_docs", cwd=str(broken.folder), source="broken")
    found = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    loading.thread.join(timeout=LOADING_REQUEST_SEC)
    status = env.call_admin("status", format="json")
    # 検証
    sources = {dig(item, "id"): item for item in as_yaml_list(dig(status.data, "sources"))}
    assert failed.is_error
    assert "SourceNotServedError" in failed.text
    assert not found.is_error
    assert "doc-1" in found.text
    assert status.data["loading"] is False
    assert dig(sources, "broken", "status") == "not_served"
    assert any("sources[0]" in error for error in strings(dig(sources, "broken", "errors")))
    assert any(
        "broken を読み込めない" in error for error in strings(dig(sources, "broken", "errors"))
    )
    assert dig(sources, "sample", "status") == "serving"
    assert "broken を読み込めない" in caplog.text


IGNORED_KIND_ROW = "  - id: kind_a\n    paths: [kind_a/*.yaml]\n    schema: schemas/a.schema.yaml\n"


def test_normal_when_ignored_config_first(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """先頭の設定が default_ref に無く .gitignore で無視されていれば、設定をディスクから、スキーマを default_ref から読む（正常系）。"""
    # 準備
    files = {k: v for k, v in sample_file_set().items() if k != "project-index.yaml"}
    files[".gitignore"] = "project-index.local.yaml\n"
    sample = make_source("sample", files, config_names=("project-index.local.yaml",))
    run_git(sample.folder, "branch", "master")
    schema = (sample.folder / "schemas" / "sample.schema.yaml").read_text(encoding="utf-8")
    commit_all(sample.folder, {"schemas/a.schema.yaml": schema})
    run_git(sample.folder, "checkout", "master")
    local = sample.folder / "project-index.local.yaml"
    local.write_text(sample_config_text(IGNORED_KIND_ROW), encoding="utf-8")
    # 実行
    env = make_server(sample)
    result = env.call("describe", cwd=str(sample.folder), source="sample", format="json")
    # 検証
    assert result.is_error is False
    data = result.data
    assert "kind_a" in {str(dig(kind, "id")) for kind in as_yaml_list(dig(data, "kinds"))}
    assert not (sample.folder / "schemas" / "a.schema.yaml").exists()
    assert env.handlers.registry.get("sample").root == sample.folder


def test_normal_when_first_config_not_committed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """.gitignore していない先頭の設定が default_ref に無い配信元を外して配信する（正常系）。"""
    # 準備
    sample = make_source("sample")
    files = {k: v for k, v in sample_file_set().items() if k != "project-index.yaml"}
    uncommitted = make_source("uncommitted", files)
    (uncommitted.folder / "project-index.yaml").write_text(
        sample_config_text(name="uncommitted"), encoding="utf-8"
    )
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(sample, uncommitted)
    # 検証
    assert env.client.get("/sources/uncommitted/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert "uncommitted: config[0]: develop に project-index.yaml がありません" in caplog.text


def test_normal_when_xdg_dirs_set(
    make_source: Callable[..., SourceSpec],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    tmp_path: Path,
) -> None:
    """PROJECT_INDEX_CONFIG が無ければ XDG_CONFIG_HOME の下の端末の設定を読み、状態とログを決めた置き場に書く（正常系）。"""
    # 準備
    sample = make_source("sample")
    config_home = tmp_path / "xdg-config"
    state_home = tmp_path / "xdg-state"
    override = tmp_path / "override"
    configured = tmp_path / "configured"
    home = tmp_path / "home"
    settings = config_home / "project-index" / "settings.yaml"
    settings.parent.mkdir(parents=True)
    base = (
        'version: "1"\n'
        f"clone: {tmp_path / 'clone'}\n"
        "sources:\n"
        "  - id: sample\n"
        f"    config: [{sample.config[0]}]\n"
        f"    scope: {{read: [{sample.folder}]}}\n"
    )
    env = {
        "XDG_CONFIG_HOME": str(config_home),
        "XDG_STATE_HOME": str(state_home),
        "HOME": str(home),
    }

    def serve_once(extra_env: dict[str, str]) -> int:
        port = free_port()
        process = start_serve(None, port, extra_env={**env, **extra_env})
        wait_until_serving(process, port)
        code = httpx.get(f"http://127.0.0.1:{port}/sources/sample/docs", timeout=30).status_code
        process.terminate()
        process.wait(timeout=15)
        return code

    # 実行
    settings.write_text(base, encoding="utf-8")
    first = serve_once({})
    first_log = (state_home / "project-index" / "logs" / "project-index.log").is_file()
    shutil.rmtree(state_home)
    settings.write_text(base + f"state_dir: {configured}\n", encoding="utf-8")
    second = serve_once({"PROJECT_INDEX_STATE_DIR": str(override)})
    settings.write_text(base, encoding="utf-8")
    third = serve_once({"XDG_STATE_HOME": "rel"})
    # 検証
    assert first == 200
    assert first_log
    assert second == 200
    assert (override / "logs" / "project-index.log").is_file()
    assert not configured.exists()
    assert third == 200
    assert (home / ".local" / "state" / "project-index" / "logs" / "project-index.log").is_file()
    assert not (Path.cwd() / "rel").exists()
    assert not state_home.exists()


BRAIN_CONFIG = (
    "name: brain\n"
    "paths_base: ../../..\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/knowhow/*.yaml, content/node-docs/shared/*.yaml]\n"
    "    schema: note.schema.yaml\n"
)


def test_normal_when_paths_base_set(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """paths_base を持つ配信元を、paths を基準のフォルダから解いて配信し、スキーマは describe と読み取り API の配信元の設定とも設定ファイルのフォルダから解く（正常系）。"""
    # 準備
    files = {
        "content/node-docs/brain/project-index.yaml": BRAIN_CONFIG,
        "content/node-docs/brain/note.schema.yaml": "title: note\ntype: object\n",
        "docs/knowhow/a.yaml": "id: a\nname: ノウハウ A\n",
        "content/node-docs/shared/b.yaml": "id: b\nname: 共有 B\n",
        "docs/design/c.yaml": "id: c\nname: 設計 C\n",
    }
    brain = make_source(
        "brain", files, config_names=("content/node-docs/brain/project-index.yaml",)
    )
    env = make_server(brain)
    cwd = str(brain.folder / "content" / "node-docs" / "brain")
    # 実行
    found = env.call("search_docs", cwd=cwd, source="brain", format="json")
    listed = env.client.get("/sources/brain/docs")
    schema = env.call("describe", cwd=cwd, source="brain", kind="note", format="json")
    config = env.client.get("/sources/brain/config", params={"schemas": "true"})
    # 検証
    assert sorted(str(dig(item, "id")) for item in as_yaml_list(dig(found.data, "items"))) == [
        "a",
        "b",
    ]
    assert sorted(row["path"] for row in listed.json()["documents"]) == [
        "content/node-docs/shared/b.yaml",
        "docs/knowhow/a.yaml",
    ]
    assert dig(schema.data, "schema", "title") == "note"
    assert config.json()["schemas"]["note"]["title"] == "note"


def test_normal_when_terminal_config_has_unknown_top_level_key(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
) -> None:
    """端末の設定の最上位の知らないキーを違反にせず、警告のログと引数なしの describe の警告に残して配信を始める（正常系）。"""
    # 準備
    sample = make_source("sample")
    settings = write_settings(sample, extra="mindstella:\n  threads: 3\nprot: 9000")
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    with httpx.Client(timeout=15) as client:
        docs = client.get(f"http://127.0.0.1:{port}/sources/sample/docs")
        described = _tool_data(
            call_tool(client, port, "/mcp/", "describe", cwd=str(sample.folder), format="json")
        )
    process.terminate()
    process.wait(timeout=15)
    logs = process.stderr.read() if process.stderr else ""
    # 検証
    assert docs.status_code == 200
    assert str(settings) in logs
    assert "mindstella, prot" in logs
    unknown = [w for w in strings(dig(described, "warnings")) if "mindstella" in w]
    assert len(unknown) == 1
    assert "prot" in contents(dig(unknown, 0))


EXPORTED_LINE = "リビジョンを書き出した"
STOPPED_LINE = "裏のリビジョンの書き出しを止めた"


def _exported(caplog: pytest.LogCaptureFixture) -> list[str]:
    """ログの『リビジョンを書き出した』の行を返す。"""
    return [
        record.getMessage() for record in caplog.records if EXPORTED_LINE in record.getMessage()
    ]


def test_normal_when_default_ref_exported_in_background(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """読み込みと検査の後に、Git の配信元の default_ref の commit を裏で書き出す（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False)
    commit = run_git(sample.folder, "rev-parse", "develop").strip()
    caplog.set_level(logging.INFO, logger=snapshot_module.__name__)
    env = make_server(sample, notes)
    # 実行
    env.wait_background()
    exported_before = _exported(caplog)
    response = env.client.get("/sources/sample/docs")
    # 検証
    snapshots = env.state_dir / "snapshots"
    assert [path.name for path in snapshots.glob("*/*")] == [commit]
    assert len(exported_before) == 1
    assert commit in exported_before[0]
    assert response.status_code == 200
    assert _exported(caplog) == exported_before


# 起動時のリビジョンの書き出しの削除のログ
PRUNED_LINE = "リビジョンの書き出しを削除した"
# 前のプロセスの書き出しに置く commit のフォルダ 1 つの大きさ（バイト）
_PLACED_BYTES = 10_000
_DAY_SEC = 24 * 60 * 60


def _place_snapshot(folder: Path, age_days: float) -> Path:
    """`_PLACED_BYTES` のファイル 1 つを持つ書き出しのフォルダを作り、更新日時を `age_days` 日前にする。"""
    folder.mkdir(parents=True)
    (folder / "a.yaml").write_bytes(b"x" * _PLACED_BYTES)
    stamp = time.time() - age_days * _DAY_SEC
    os.utime(folder, (stamp, stamp))
    return folder


def test_normal_when_snapshots_pruned_on_start(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """起動時に裏で、期限・容量の上限を超えた書き出しと使用しなくなった repo のフォルダを削除してから default_ref を書き出す（正常系）。"""
    # 準備
    sample = make_source("sample")
    commit = run_git(sample.folder, "rev-parse", "develop").strip()
    repo_root = Path(run_git(sample.folder, "rev-parse", "--show-toplevel").strip())
    main_bytes = sum(
        int(line.split()[3])
        for line in run_git(sample.folder, "ls-tree", "-r", "-l", "develop").splitlines()
    )
    # main の書き出しは、期限内の commit のフォルダ 1 つ以下の大きさにする
    assert main_bytes <= _PLACED_BYTES
    snapshots = tmp_path / "state" / "snapshots"
    sample_dir = snapshots / hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:12]
    oldest = _place_snapshot(sample_dir / ("a" * 40), age_days=3)
    middle = _place_snapshot(sample_dir / ("b" * 40), age_days=2)
    newest = _place_snapshot(sample_dir / ("c" * 40), age_days=1)
    expired = _place_snapshot(sample_dir / ("d" * 40), age_days=8)
    recent_tmp = _place_snapshot(sample_dir / f"{'e' * 40}.tmp", age_days=1)
    other_dir = snapshots / "otherrepo000"
    _place_snapshot(other_dir / ("f" * 40), age_days=8)
    _place_snapshot(other_dir / f"{'0' * 40}.tmp", age_days=8)
    # 3 つと期限内の .tmp の合計は上限を超え、2 つと期限内の .tmp と main の合計は上限以下
    max_bytes = 3 * _PLACED_BYTES + _PLACED_BYTES - 1
    caplog.set_level(logging.INFO, logger=snapshot_module.__name__)
    env = make_server(
        sample,
        settings_extra=(f"snapshot_max_gb: {max_bytes / 1024**3!r}\nsnapshot_retention_days: 7\n"),
    )
    # 実行
    env.wait_background()
    deadline = time.monotonic() + 30
    while env.handlers.snapshots.pruning:
        assert time.monotonic() < deadline, "裏の削除が上限の時間までに済まなかった"
        time.sleep(0.05)
    response = env.client.get("/sources/sample/docs/docs/doc-1.yaml")
    # 検証
    pruned = [r.getMessage() for r in caplog.records if PRUNED_LINE in r.getMessage()]
    assert not expired.exists()
    assert not other_dir.exists()
    assert not oldest.exists()
    assert middle.exists()
    assert newest.exists()
    assert recent_tmp.exists()
    assert (sample_dir / commit).is_dir()
    assert response.status_code == 200
    assert len(_exported(caplog)) == 1
    assert len(pruned) == 1
    assert "5 フォルダ" in pruned[0]


def test_normal_when_background_export_times_out(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    time_out_archive: Callable[..., list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """裏の書き出しが上限で止まっても配信を続け、文書の取得と単語での検索は、書き出さずに結果を返却する（正常系）。"""
    # 準備
    sample = make_source("sample")
    commit = run_git(sample.folder, "rev-parse", "develop").strip()
    failed = time_out_archive(times=1)
    caplog.set_level(logging.INFO, logger=snapshot_module.__name__)
    env = make_server(sample)
    env.wait_background()
    # 実行
    status = env.call_admin("status", format="json")
    exported_before = _exported(caplog)
    # 文書の一覧より前に取得し、一覧の読み込み結果を使用せずに書き出さないことを確認する
    document = env.client.get("/sources/sample/docs/docs/doc-1.yaml")
    exported_after_document = _exported(caplog)
    found = env.client.get("/sources/sample/search", params={"q": "文書"})
    response = env.client.get("/sources/sample/docs")
    # 検証
    stopped = [r.getMessage() for r in caplog.records if STOPPED_LINE in r.getMessage()]
    assert failed == [commit]
    assert len(stopped) == 1
    assert commit in stopped[0]
    assert "60 秒・設定のキー timeouts.git_archive_sec" in stopped[0]
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(dig(status.data, "sources"))
    ] == [("sample", "serving")]
    assert status.data["exporting"] is False
    assert exported_before == []
    assert document.status_code == 200
    assert exported_after_document == []
    assert found.status_code == 200
    assert response.status_code == 200
    assert _exported(caplog) == []


def test_normal_when_disk_storage(
    make_local_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Git のリポジトリの中の disk の配信元を、登録したフォルダの設定・スキーマ・スクリプトで配信する（正常系）。"""
    # 準備
    company = make_local_source()
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(company)
    docs = env.client.get("/sources/company/docs")
    refs = env.client.get("/sources/company/refs")
    # 検証
    assert docs.status_code == 200
    assert [row["bodyPath"] for row in docs.json()["documents"]] == ["src/app.py"]
    assert refs.json()["git"] is False
    assert "config[0]: develop に project-index.local.yaml がありません" not in caplog.text


def test_normal_when_git_storage_outside_work_tree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Git の作業ツリーの外部のフォルダに storage.type: git を指定した配信元を外して配信する（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False, storage="git")
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(sample, notes)
    # 検証
    assert env.client.get("/sources/notes/docs").status_code == 404
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert env.call("describe", cwd=str(sample.folder)).is_error is False
    assert (
        "notes: sources[1].storage.type: フォルダが Git の作業ツリーの中にありません" in caplog.text
    )


def test_normal_when_builtin_source_added(
    make_builtin_clone: Callable[[], Path],
    write_settings: Callable[..., Path],
    make_server: Callable[..., ServerEnv],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    tmp_path: Path,
) -> None:
    """端末の設定に project-index の行が無いとき、クローンの手順書・エージェントフロー・判定フローチャートを組み込みの配信元として加える（正常系）。"""
    # 準備
    clone = make_builtin_clone()
    before = {path: path.read_bytes() for path in clone.rglob("*") if path.is_file()}
    settings = write_settings()
    settings_text = settings.read_text(encoding="utf-8")
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    sources = httpx.get(f"http://127.0.0.1:{port}/sources", timeout=10)
    process.terminate()
    process.wait(timeout=15)
    output = process.stdout.read() if process.stdout else ""
    env = make_server()
    guide = env.call(
        "search_docs", cwd=str(tmp_path), source="project-index", outside_scope=True, format="json"
    )
    # 検証
    assert "project-index（組み込み）" in output
    assert "project-index" not in [row["id"] for row in sources.json()["sources"]]
    assert not guide.is_error
    assert sorted(str(dig(doc, "id")) for doc in as_yaml_list(dig(guide.data, "items"))) == [
        "flowchart-metadata-alias",
        "flowchart-metadata-draft",
        "flowchart-metadata-related",
        "guide-setup-install",
        "register-source",
    ]
    assert guide.data.get("notes", []) == []
    assert settings.read_text(encoding="utf-8") == settings_text
    assert {path: path.read_bytes() for path in clone.rglob("*") if path.is_file()} == before


def test_normal_when_builtin_source_registered(
    make_builtin_clone: Callable[[], Path],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
) -> None:
    """端末の設定に project-index の行があるときは、組み込みの配信元を加えない（正常系）。"""
    # 準備
    clone = make_builtin_clone()
    registered = clone / "registered.yaml"
    registered.write_text(
        'version: "3"\n'
        "name: project-index\n"
        "documents:\n"
        "  - id: guide\n"
        "    paths: [docs/guide/*/*.yaml]\n"
        "    schema: schemas/builtin-document.schema.yaml\n"
        "  - id: src\n"
        "    paths: [src/files.yaml]\n"
        "    schema: templates/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n",
        encoding="utf-8",
    )
    spec = SourceSpec(
        id="project-index", folder=clone, config=[registered], scope_read=[clone], storage="disk"
    )
    settings = write_settings(spec)
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    sources = httpx.get(f"http://127.0.0.1:{port}/sources", timeout=10)
    with httpx.Client(timeout=15) as client:
        found = _tool_data(
            call_tool(
                client,
                port,
                "/mcp/",
                "search_docs",
                cwd=str(clone),
                source="project-index",
                view="ids",
                format="json",
            )
        )
    process.terminate()
    process.wait(timeout=15)
    output = process.stdout.read() if process.stdout else ""
    # 検証
    assert output.splitlines().count("project-index") == 1
    assert "project-index（組み込み）" not in output
    assert [row["id"] for row in sources.json()["sources"]] == ["project-index"]
    assert {str(dig(item, "id")) for item in as_yaml_list(dig(found, "items"))} == {
        "guide-setup-install",
        "src/app.py",
    }


def test_normal_when_builtin_source_unavailable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """クローンに project-index.yaml が無いときは、警告を書いて組み込みの配信元を加えずに起動を続ける（正常系）。"""
    # 準備
    sample = make_source("sample")
    caplog.set_level(logging.WARNING)
    # 実行
    env = make_server(sample)
    guide = env.call(
        "search_docs", cwd=str(sample.folder), source="project-index", outside_scope=True
    )
    # 検証
    assert env.client.get("/sources/sample/docs").status_code == 200
    assert "組み込みの配信元を加えなかった" in caplog.text
    assert str(tmp_path / "clone" / "project-index.yaml") in caplog.text
    assert guide.is_error
    assert "UnknownSourceError" in guide.text
    assert "配信元 project-index はありません" in guide.text


def test_normal_when_direct_commit_config_invalid(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """直コミットの設定の型の誤りは配信元を外し、許可する種類の実在とワークツリーの欠けは配信を続けて直コミットだけを断る（正常系）。"""
    # 準備
    local = tmp_path / "local"
    local.mkdir()
    files = {
        "schemas/note.schema.yaml": NOTE_SCHEMA,
        "schemas/rule.schema.yaml": DIRECT_RULE_SCHEMA,
        "scripts/list.py": NOTE_LIST_SCRIPT,
        "notes/n1.yaml": "id: n1\nname: メモ 1\n",
    }
    broken = make_source(
        "broken-dc",
        {
            **files,
            "project-index.yaml": direct_commit_config()
            .replace("name: sample", "name: broken-dc")
            .replace("kinds: [note]", "kinds: note"),
        },
        branch="master",
    )
    sample = make_source(
        "sample",
        {**files, "project-index.yaml": direct_commit_config(kinds=("note", "meme"))},
        branch="master",
    )
    sample.direct_commit_scope = [local]
    sample.direct_commit_kinds = {"note": [local], "rule": [local]}
    notes2 = make_source(
        "notes2",
        {
            **files,
            "project-index.yaml": direct_commit_config().replace("name: sample", "name: notes2"),
        },
        branch="master",
    )
    notes2.direct_commit_scope = [local]
    # 配信元の default_ref の develop を作る（develop を指すワークツリーは作らない）
    run_git(broken.folder, "branch", "develop")
    run_git(sample.folder, "branch", "develop")
    run_git(notes2.folder, "branch", "develop")
    caplog.set_level(logging.WARNING)
    create = {"op": "create", "kind": "note", "data": {"id": "n9", "name": "メモ 9"}}
    # 実行
    env = make_server(broken, sample, notes2)
    broken_docs = env.client.get("/sources/broken-dc/docs")
    sample_docs = env.client.get("/sources/sample/docs")
    sample_write = env.call(
        "write_docs", cwd=str(local), source="sample", operations=[create], commit={"message": "m"}
    )
    notes2_write = env.call(
        "write_docs", cwd=str(local), source="notes2", operations=[create], commit={"message": "m"}
    )
    # 検証
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert broken_docs.status_code == 404
    assert any("broken-dc" in m and "direct_commit.kinds" in m for m in errors)
    assert sample_docs.status_code == 200
    assert any(
        "sample" in m and "direct_commit.kinds[1]" in m and "直コミットだけを断る" in m
        for m in errors
    )
    assert any("notes2" in m and "direct_commit.branch" in m for m in warnings)
    assert any("sample" in m and "sources[].direct_commit.kinds.rule" in m for m in warnings)
    assert "DirectCommitNotConfiguredError" in sample_write.text
    assert "CommitWorktreeNotFoundError" in notes2_write.text


def test_normal_when_search_exclude_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """search_exclude に違反する行だけを除外し、同じ配信元のほかの行は配信する（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = (
        "    search_exclude: {field: status, op: like, values: [inactive]}\n"
        "  - id: notes\n"
        "    paths: [notes/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
    )
    files = sample_file_set(**{"project-index.yaml": sample_config_text(extra, name="broken")})
    files["notes/note-1.yaml"] = "id: note-1\nname: メモ 1\n"
    broken = make_source("broken", files)
    caplog.set_level(logging.ERROR)
    # 実行
    env = make_server(sample, broken)
    response = env.client.get("/sources/broken/docs")
    # 検証
    assert response.status_code == 200
    assert [row["kind"] for row in response.json()["documents"]] == ["notes"]
    assert env.client.get("/sources/sample/docs").status_code == 200
    logs = [record.getMessage() for record in caplog.records]
    assert any(
        m.startswith("broken: documents[0].search_exclude.op:")
        and "この行だけを除外して配信を続けます" in m
        for m in logs
    )


def test_normal_when_document_row_invalid(
    make_source: Callable[..., SourceSpec],
    make_builtin_clone: Callable[[], Path],
    partial_file_set: Callable[[], dict[str, str]],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """スキーマを読み込めない行だけを除外し、同じ配信元のほかの行は配信する（正常系）。"""
    # 準備
    make_builtin_clone()
    sample = make_source("sample")
    partial = make_source("partial", partial_file_set())
    settings = write_settings(sample, partial)
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    # 実行
    docs = httpx.get(f"http://127.0.0.1:{port}/sources/partial/docs", timeout=10)
    status = _mcp(
        port,
        "/_admin/mcp/",
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "status", "arguments": {"format": "json"}},
        },
    )
    process.terminate()
    process.wait(timeout=15)
    output = process.stdout.read() if process.stdout else ""
    errors = process.stderr.read() if process.stderr else ""
    # 検証
    assert docs.status_code == 200
    assert [row["kind"] for row in docs.json()["documents"]] == ["rules"]
    error_lines = [line for line in errors.splitlines() if "partial: documents[1].schema:" in line]
    assert error_lines
    assert all("この行だけを除外して配信を続けます" in line for line in error_lines)
    assert "partial" in output
    states = status.json()["result"]["structuredContent"]["sources"]
    excluded = next(state for state in states if state["id"] == "partial")["excluded_rows"]
    assert [(row["index"], row["kind"]) for row in excluded] == [(1, "specs")]
    assert excluded[0]["errors"][0].startswith("documents[1].schema: ")


def test_normal_when_sqlite_file_unopenable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite のファイルを開けない行だけを配信せずに警告し、ほかの行は配信する（正常系）。"""
    from tests.integration.server.conftest import sqlite_files, write_notes_db

    # 準備
    sample = make_source("sample", sqlite_files())
    db = sample.folder / "data" / "notes.db"
    caplog.set_level(logging.WARNING)
    # 実行
    env = make_server(sample)
    env.wait_background()
    cwd = str(sample.folder)
    yaml_docs = env.call("search_docs", cwd=cwd, view="ids", format="json")
    summary = env.call("describe", cwd=cwd, format="json")
    listed = env.call("describe", cwd=cwd, warnings="full", format="json")
    db_created = db.exists()
    write_notes_db(sample.folder)
    rows = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "kind", "op": "eq", "values": ["notes_db"]},
        view="ids",
        format="json",
    )
    # 検証
    logs = [record.getMessage() for record in caplog.records if "notes_db" in record.getMessage()]
    assert [dig(item, "id") for item in as_yaml_list(dig(yaml_docs.data, "items"))] == [
        "doc-1",
        "doc-2",
    ]
    assert any(
        w.startswith("sample: notes_db: ") and "data/notes.db" in w
        for w in strings(dig(listed.data, "warnings"))
    )
    assert strings(dig(summary.data, "warnings")) == ["sample: SQLite の行の警告 1"]
    assert len(logs) == 1
    assert "sample" in logs[0]
    assert "data/notes.db" in logs[0]
    assert db_created is False
    assert [dig(item, "id") for item in as_yaml_list(dig(rows.data, "items"))] == ["n1", "n2"]


# 稼働中の記録・キャッシュの破棄・1 単位の超過のログの書き出し
RECORD_LINE = "稼働中の記録（"
EVICTED_LINE = "キャッシュを破棄した（"
SINGLE_UNIT_LINE = "キャッシュの 1 単位がメモリの上限を超えている"
_BYTES_PER_MB = 1024 * 1024
# キャッシュの上限のテストの配信元が持つ文書の数。
# 本文は約 50,000 文字で、1 つの配信元のリビジョンの文書の大きさの見積もりは約 2.8 MB になる
_BULK_COUNT = 20
_BULK_CHARS = 50_000
# 補正と稼働中の記録の間隔（秒）
_SHORT_INTERVAL_SEC = 0.05
# 差し替えた RSS の、キャッシュを除いた一定の値（バイト）
_FIXED_RSS = 100 * _BYTES_PER_MB


@dataclass
class _FakeRss:
    """差し替えた RSS（`ledger` があれば、キャッシュの大きさの合計と `growth` を加える）。"""

    ledger: CacheLedger | None = None
    growth: int = 0

    def read(self) -> int:
        total = 0 if self.ledger is None else self.ledger.total
        return _FIXED_RSS + total + self.growth


@pytest.fixture
def fake_rss(monkeypatch: pytest.MonkeyPatch) -> _FakeRss:
    """上限の補正が使用する RSS の取得を差し替え、補正と稼働中の記録の間隔を短くする。"""
    rss = _FakeRss()
    monkeypatch.setattr(cache_budget_module, "read_rss_bytes", rss.read)
    monkeypatch.setattr(cache_budget_module, "ADJUST_INTERVAL_SEC", _SHORT_INTERVAL_SEC)
    monkeypatch.setattr(
        lifespan_module,
        "record_periodically",
        functools.partial(record_periodically, interval=_SHORT_INTERVAL_SEC),
    )
    return rss


def _bulk_files(name: str) -> dict[str, str]:
    """数と本文の大きさが同じ文書を持つ、配信元のファイル一式を返す。"""
    docs = {
        f"docs/doc-{number:02}.yaml": sample_doc(
            f"doc-{number:02}", f"doc {number}", description="x" * _BULK_CHARS
        )
        for number in range(1, _BULK_COUNT + 1)
    }
    base = sample_files(**{"project-index.yaml": sample_config(name=name)})
    return {path: text for path, text in base.items() if not path.startswith("docs/")} | docs


def _max_gb(megabytes: float) -> str:
    """`cache_max_gb` を MB の値で指定する端末の設定の行を返す。"""
    return f"cache_max_gb: {megabytes / 1024!r}\n"


def _records(caplog: pytest.LogCaptureFixture, prefix: str) -> list[logging.LogRecord]:
    """本文が `prefix` で始まるログの行を返す。"""
    return [record for record in caplog.records if record.getMessage().startswith(prefix)]


def _log_number(record: logging.LogRecord, name: str) -> float:
    """ログの本文の `{name}={数}` の数を返す。"""
    found = re.search(rf"\b{name}=([\d.]+)", record.getMessage())
    assert found is not None, record.getMessage()
    return float(found[1])


def _wait_record(
    caplog: pytest.LogCaptureFixture,
    *,
    limit_mb: float | None = None,
    max_cache_mb: float = math.inf,
) -> logging.LogRecord:
    """呼び出しの後に出力された稼働中の記録を返す。

    `limit_mb` があれば補正した上限がその値になるまで、`max_cache_mb` があれば破棄が済んで
    キャッシュの大きさがその値以下になるまで待つ。
    """
    seen = len(_records(caplog, RECORD_LINE))
    deadline = time.monotonic() + 30
    while True:
        assert time.monotonic() < deadline, "稼働中の記録が上限の時間までに出力されなかった"
        # 呼び出しの時点で集計の途中だった 1 行を除く
        for record in _records(caplog, RECORD_LINE)[seen + 1 :]:
            matched = limit_mb is None or _log_number(record, "cache_limit_mb") == limit_mb
            if matched and _log_number(record, "cache_mb") <= max_cache_mb:
                return record
        time.sleep(_SHORT_INTERVAL_SEC)


def _cache_rows(record: logging.LogRecord, kind: str) -> dict[str | None, tuple[int, float | None]]:
    """稼働中の記録の内訳のうち、種類が `kind` の要素の、配信元 → (件数, 大きさ) を返す。"""
    rows = cast("list[dict[str, object]]", vars(record)["cache"])
    return {
        cast("str | None", row["source"]): (
            cast("int", row["entries"]),
            cast("float | None", row["mb"]),
        )
        for row in rows
        if row["kind"] == kind
    }


def _evicted_revisions(records: list[logging.LogRecord]) -> list[object]:
    """破棄のログの行が挙げたリビジョンの文書の配信元を、破棄した順に返す。"""
    return [
        item["source"]
        for record in records
        for item in cast("list[dict[str, object]]", vars(record)["evicted_items"])
        if item["kind"] == "revision"
    ]


def test_normal_when_cache_evicted_over_memory_limit(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    add_worktree: Callable[..., Path],
    fake_rss: _FakeRss,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """最も前に使用した配信元のリビジョンの文書を破棄し、次の要求で再読み込みする（正常系）。"""
    # 準備
    specs = [make_source(name, _bulk_files(name)) for name in ("first", "second", "third")]
    caplog.set_level(logging.INFO)
    # リビジョンの文書は、2 つの配信元で約 5.6 MB、3 つで約 8.4 MB になる
    loading = make_loading_server(*specs, settings_extra=_max_gb(8))
    fake_rss.ledger = loading.env.handlers.store.caches.ledger
    loading.finish()
    env = loading.env
    env.wait_background()
    # 大きさを見積もらない種類（配信元の設定・種類のスキーマ）を保持させる
    worktree = str(add_worktree(env.folders["first"]))
    counted = env.call("search_docs", source="first", cwd=worktree, view="count")
    env.client.get("/sources/first/docs/docs/doc-01.yaml")
    # 実行
    env.client.get("/sources/first/docs")
    before = env.client.get("/sources/second/docs")
    env.client.get("/sources/first/docs")
    seen = len(_records(caplog, EVICTED_LINE))
    third = env.client.get("/sources/third/docs")
    evicted = _records(caplog, EVICTED_LINE)[seen:]
    record = _wait_record(caplog)
    after = env.client.get("/sources/second/docs")
    # 検証
    assert third.status_code == 200
    assert _evicted_revisions(evicted) == ["second"]
    assert _log_number(evicted[-1], "evicted") >= 1
    assert _log_number(evicted[-1], "freed_mb") > 0
    assert _log_number(evicted[-1], "cache_mb") <= _log_number(evicted[-1], "cache_limit_mb")
    revisions = _cache_rows(record, "revision")
    assert sorted(revisions, key=str) == ["first", "third"]
    assert [revisions[name][0] for name in ("first", "third")] == [20, 20]
    assert all(mb is not None and mb > 0 for _, mb in revisions.values())
    configs = _cache_rows(record, "source_config")
    schemas = _cache_rows(record, "schema")
    assert counted.is_error is False
    assert configs["first"][0] >= 1
    assert configs["first"][1] is None
    assert schemas[None][0] >= 1
    assert schemas[None][1] is None
    assert before.status_code == 200
    assert after.status_code == 200
    assert after.json() == before.json()


def test_normal_when_cache_limit_adjusted_by_rss(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    fake_rss: _FakeRss,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RSS の増加のうちキャッシュに含まれない分を上限から差し引き、減れば設定した上限まで戻す（正常系）。"""
    # 準備
    specs = [make_source(name, _bulk_files(name)) for name in ("first", "second")]
    caplog.set_level(logging.INFO)
    loading = make_loading_server(*specs, settings_extra=_max_gb(8))
    fake_rss.ledger = loading.env.handlers.store.caches.ledger
    loading.finish()
    env = loading.env
    env.wait_background()
    # 実行
    responses = [env.client.get(f"/sources/{name}/docs") for name in ("first", "second")]
    seen = len(_records(caplog, EVICTED_LINE))
    fake_rss.growth = 4 * _BYTES_PER_MB
    halved = _wait_record(caplog, limit_mb=4.0, max_cache_mb=4.0)
    evicted = _records(caplog, EVICTED_LINE)[seen:]
    fake_rss.growth = 16 * _BYTES_PER_MB
    floored = _wait_record(caplog, limit_mb=2.0)
    fake_rss.growth = 0
    restored = _wait_record(caplog, limit_mb=8.0)
    # 検証
    assert [response.status_code for response in responses] == [200, 200]
    assert _log_number(halved, "cache_limit_mb") == 4.0
    assert _log_number(halved, "cache_mb") <= 4.0
    assert _evicted_revisions(evicted) == ["first"]
    assert _log_number(floored, "cache_limit_mb") == 2.0
    assert _log_number(restored, "cache_limit_mb") == 8.0


def test_normal_when_single_cache_unit_exceeds_memory_limit(
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    fake_rss: _FakeRss,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """最後の 1 単位は破棄せずに保持し、警告のログを 1 回残す（正常系）。"""
    # 準備
    sample = make_source("sample", _bulk_files("sample"))
    caplog.set_level(logging.INFO)
    # リビジョンの文書は約 2.8 MB になる
    loading = make_loading_server(sample, settings_extra=_max_gb(1))
    fake_rss.ledger = loading.env.handlers.store.caches.ledger
    loading.finish()
    env = loading.env
    env.wait_background()
    # 実行
    responses = [env.client.get("/sources/sample/docs") for _ in range(2)]
    record = _wait_record(caplog)
    # 検証
    warned = [
        r.getMessage()
        for r in _records(caplog, SINGLE_UNIT_LINE)
        if "kind=revision source=sample" in r.getMessage()
    ]
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert len(warned) == 1
    assert re.search(r" mb=[\d.]+ limit_mb=1\.00", warned[0])
    assert _cache_rows(record, "revision")["sample"][0] == 20


def test_normal_when_stopped(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """停止の要求で終了し、書き込みの後の通知の判定の子プロセスを残さない（正常系）。"""
    # 準備
    port = free_port()
    process = start_serve(write_settings(make_source("sample")), port)
    wait_until_serving(process, port)
    judges = started_judges(process.pid)
    # 実行
    process.terminate()
    process.wait(timeout=15)
    # 検証
    wait_judges_gone(judges)


def test_normal_when_killed(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """後片付けをせずに終了しても、判定の子プロセスが自身で終了する（正常系）。"""
    # 準備
    port = free_port()
    process = start_serve(write_settings(make_source("sample")), port)
    wait_until_serving(process, port)
    judges = started_judges(process.pid)
    # 実行
    process.kill()
    process.wait(timeout=15)
    # 検証
    wait_judges_gone(judges)


# 保存先の手入れの間隔（秒）
_UPKEEP_INTERVAL_SEC = 0.05
_RECREATED_LOG = "解析結果の保存先を再作成した"
_NOT_SAVED_LOG = "解析結果を保存できない"
_DELETED_LOG = "解析結果を削除した"


def _documents(run: ServerRun, source: str = "sample") -> list[YamlObject]:
    """読み取り API で文書の一覧を取得する。"""
    response = run.env.client.get(f"/sources/{source}/docs")
    assert response.status_code == 200
    return cast("list[YamlObject]", response.json()["documents"])


def _source_status(run: ServerRun, source: str) -> YamlObject:
    """管理の MCP の `status` の、配信元の行を返す。"""
    status = run.env.call_admin("status", format="json").data
    return next(
        row
        for row in cast("list[YamlObject]", as_yaml_list(status["sources"]))
        if row["id"] == source
    )


def test_normal_when_parse_results_reused(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    commit_all: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """前のプロセスが保存した解析結果を使用し、変わった文書のみを解析する（正常系）。"""
    # 準備
    sample = make_source(
        "sample", sample_files(**{"docs/doc-3.yaml": sample_doc("doc-3", "文書 3")})
    )
    caplog.set_level(logging.INFO)
    first = start_run(sample)
    first.stop()
    commit_all(
        sample.folder,
        {
            "docs/doc-1.yaml": sample_doc("doc-1", "変更後の文書 1"),
            "docs/doc-4.yaml": sample_doc("doc-4", "文書 4"),
        },
        delete=("docs/doc-2.yaml",),
    )
    caplog.clear()
    # 実行
    second = start_run(sample)
    second.env.wait_background()
    status = second.env.call_admin("status", format="json").data
    documents = _documents(second)
    counts = loaded_counts(caplog, source="sample")
    second.stop()
    fresh = _documents(start_run(sample, state="fresh"))
    # 検証
    assert status["checking"] is False
    assert [row["id"] for row in documents] == ["doc-1", "doc-3", "doc-4"]
    assert documents[0]["name"] == "変更後の文書 1"
    assert documents == fresh
    assert counts.parsed == 2
    assert counts.stored >= 1


@pytest.mark.parametrize("name", ["format", "unicode", "ruamel.yaml"])
def test_normal_when_parse_store_version_mismatch(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """形式の番号の値が一致しない保存先を、削除して再作成する（正常系）。"""
    # 準備
    sample = make_source("sample")
    caplog.set_level(logging.INFO)
    first = start_run(sample)
    before = _documents(first)
    first.stop()
    state_dir = first.env.state_dir
    current = read_parse_store(state_dir, "SELECT value FROM meta WHERE key = ?", name)[0][0]
    read_parse_store(state_dir, "UPDATE meta SET value = 'old' WHERE key = ?", name)
    caplog.clear()
    # 実行
    second = start_run(sample)
    recreated = store_logs(caplog, _RECREATED_LOG)
    after = _documents(second)
    second.stop()
    caplog.clear()
    third = start_run(sample)
    third.stop()
    # 検証
    assert recreated == [
        (logging.INFO, f"{_RECREATED_LOG}（reason=version detail={name}: old → {current}）")
    ]
    assert after == before
    assert store_logs(caplog, _RECREATED_LOG) == []
    counts = loaded_counts(caplog, source="sample")
    assert counts.rows >= 1
    assert counts.parsed == 0


def _break_file(run: ServerRun, _monkeypatch: pytest.MonkeyPatch) -> ServerRun | None:
    """停止した後に、保存先を SQLite でない内容で上書きする。"""
    run.stop()
    (run.env.state_dir / PARSE_STORE).write_bytes(b"not a database" * 1000)
    return None


def _break_reading(run: ServerRun, monkeypatch: pytest.MonkeyPatch) -> ServerRun | None:
    """稼働中の保存先の読み取りを、1 回だけ破損のエラーにする。"""
    database = run.env.handlers.store.caches.parses.store.database
    original = database.read
    broken = threading.Event()

    def read(run_read: Callable[..., object], fallback: object) -> object:
        def fail(_connection: object, _generation: int) -> object:
            error = sqlite3.DatabaseError("file is not a database")
            error.sqlite_errorcode = sqlite3.SQLITE_NOTADB
            raise error

        if broken.is_set():
            return original(run_read, fallback)
        broken.set()
        return original(fail, fallback)

    monkeypatch.setattr(database, "read", read)
    return run


@pytest.mark.parametrize(
    "break_store",
    [pytest.param(_break_file, id="starting"), pytest.param(_break_reading, id="running")],
)
def test_normal_when_parse_store_broken(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    commit_all: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    break_store: Callable[[ServerRun, pytest.MonkeyPatch], ServerRun | None],
) -> None:
    """SQLite として開けない保存先と、稼働中に破損を表すエラーを返却した保存先を、削除して再作成する（正常系）。"""
    # 準備
    sample = make_source("sample")
    caplog.set_level(logging.INFO)
    first = start_run(sample)
    first.env.wait_background()
    running = break_store(first, monkeypatch)
    commit_all(sample.folder, {"docs/doc-3.yaml": sample_doc("doc-3", "文書 3")})
    caplog.clear()
    # 実行
    run = running or start_run(sample)
    documents = _documents(run)
    run.stop()
    # 検証
    logs = store_logs(caplog, _RECREATED_LOG)
    assert len(logs) == 1
    assert logs[0][0] == logging.WARNING
    assert "reason=broken" in logs[0][1]
    assert [row["id"] for row in documents] == ["doc-1", "doc-2", "doc-3"]
    assert read_parse_store(run.env.state_dir, "PRAGMA integrity_check") == [("ok",)]
    assert read_parse_store(run.env.state_dir, "SELECT count(*) FROM parsed_files") != [(0,)]


def _large_files(name: str) -> dict[str, str]:
    """数と本文の大きさが同じで、本文の内容が配信元ごとに異なる文書を持つファイル一式を返す。"""
    docs = {
        f"docs/doc-{number}.yaml": sample_doc(
            f"doc-{number}", f"文書 {number}", description=f"{name}-{number} " * 20_000
        )
        for number in range(1, 5)
    }
    return sample_files(**{"project-index.yaml": sample_config(name=name)}) | docs


def _age_parse_rows(state_dir: Path) -> None:
    """最終使用日時は秒の単位のため、保存済みの行を最後に使用した時刻を過去にする。"""
    for table in ("parsed_files", "parsed_documents", "parsed_bodies"):
        read_parse_store(state_dir, f"UPDATE {table} SET last_used_at = last_used_at - 100")  # noqa: S608


def test_normal_when_parse_store_over_limit(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """使用していない配信元の解析結果を削除し、ファイルの大きさを上限以下にする（正常系）。"""
    # 準備
    first = make_source("first", _large_files("alpha"))
    second = make_source("second", _large_files("gamma"))
    caplog.set_level(logging.INFO)
    both = start_run(first, second)
    before = _documents(both, "first")
    both.stop()
    state_dir = both.env.state_dir
    _age_parse_rows(state_dir)
    # 2 つの配信元の大きさの 4 分の 3 を上限にする（配信元 1 つ分は収まる）
    limit = (state_dir / PARSE_STORE).stat().st_size * 3 // 4
    extra = f"parse_store_max_gb: {limit / 1024**3!r}\n"
    caplog.clear()
    # 実行
    only = start_run(second, settings_extra=extra, interval=_UPKEEP_INTERVAL_SEC)
    wait_for(lambda: store_logs(caplog, _DELETED_LOG) != [], "解析結果が削除されなかった")
    listed = _documents(only, "second")
    deleted = _records(caplog, _DELETED_LOG)
    files = [state_dir / PARSE_STORE, state_dir / f"{PARSE_STORE}-wal"]
    size = sum(path.stat().st_size for path in files if path.is_file())
    only.stop()
    caplog.clear()
    start_run(second, settings_extra=extra).stop()
    again = loaded_counts(caplog, source="second")
    restored = start_run(first, second)
    after = _documents(restored, "first")
    # 検証
    assert [row["id"] for row in listed] == ["doc-1", "doc-2", "doc-3", "doc-4"]
    assert deleted[0].levelno == logging.INFO
    assert _log_number(deleted[-1], "store_mb") <= _log_number(deleted[-1], "limit_mb")
    assert size <= limit
    assert again.rows >= 1
    assert again.parsed == 0
    assert after == before


def test_normal_when_parse_store_unavailable(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """保存先を作成できなくても起動し、配信元のファイルを解析して配信する（正常系）。"""
    # 準備
    placed = tmp_path / "state" / PARSE_STORE / "memo.txt"
    placed.parent.mkdir(parents=True)
    placed.write_text("メモ\n", encoding="utf-8")
    caplog.set_level(logging.INFO)
    # 実行
    run = start_run(make_source("sample"), interval=_UPKEEP_INTERVAL_SEC)
    listed = [_documents(run) for _ in range(3)]
    run.stop()
    # 検証
    assert [[row["id"] for row in documents] for documents in listed] == [["doc-1", "doc-2"]] * 3
    logs = store_logs(caplog, _NOT_SAVED_LOG)
    assert len(logs) == 1
    assert logs[0][0] == logging.WARNING
    assert f"path={placed.parent} " in logs[0][1]
    assert placed.read_text(encoding="utf-8") == "メモ\n"


def test_normal_when_schema_check_reused(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    commit_all: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前のプロセスが検査したスキーマは検査せず、内容が変わったスキーマのみを検査する（正常系）。"""
    # 準備
    checked: list[object] = []
    original = Draft202012Validator.check_schema

    def check_schema(schema: dict[str, object]) -> None:
        checked.append(schema["title"])
        original(schema)

    monkeypatch.setattr(Draft202012Validator, "check_schema", check_schema)
    rows = "".join(
        f"  - id: {name}\n    paths: [{name}/*.yaml]\n    schema: schemas/{name}.schema.yaml\n"
        for name in ("extra", "wrong")
    )
    sample = make_source(
        "sample",
        sample_files(
            **{
                "project-index.yaml": sample_config(rows),
                "schemas/extra.schema.yaml": "title: 追加\ntype: object\n",
                "schemas/wrong.schema.yaml": "title: 誤り\ntype: 5\n",
            }
        ),
    )
    first = start_run(sample, interval=_UPKEEP_INTERVAL_SEC)
    before = _source_status(first, "sample")
    first_checked = sorted(set(checked), key=str)
    wait_for(
        lambda: (
            read_parse_store(first.env.state_dir, "SELECT count(*) FROM schema_checks") == [(3,)]
        ),
        "スキーマの検査の結果が保存されなかった",
    )
    first.stop()
    commit_all(sample.folder, {"schemas/extra.schema.yaml": "title: 変更後の追加\ntype: object\n"})
    checked.clear()
    # 実行
    second = start_run(sample)
    after = _source_status(second, "sample")
    second.stop()
    # 検証
    assert first_checked == ["サンプル", "誤り", "追加"]
    assert checked == ["変更後の追加"]
    assert before["excluded_rows"] == [
        {
            "index": 2,
            "kind": "wrong",
            "errors": [
                "documents[2].schema: スキーマが正しくありません:"
                " 5 is not valid under any of the given schemas"
            ],
        }
    ]
    assert after["excluded_rows"] == before["excluded_rows"]


def test_normal_when_scripts_checked_without_archive(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`git archive` が上限を超えても、スクリプトを指す配信元を配信する（正常系）。"""
    # 準備
    scripts = (
        "    converter: md\n"
        "    validators: [check]\n"
        "converters:\n"
        "  - id: md\n"
        "    run: [python3, scripts/md.py]\n"
        "validators:\n"
        "  - id: check\n"
        "    run: [python3, scripts/check.py]\n"
    )
    script = "import sys\nsys.stdin.read()\nprint('[]')\n"
    sample = make_source(
        "sample",
        sample_files(
            **{
                "project-index.yaml": sample_config(scripts),
                "scripts/md.py": script,
                "scripts/check.py": script,
            }
        ),
    )
    broken = make_source(
        "broken",
        sample_files(**{"project-index.yaml": sample_config(NO_SCRIPT_EXTRA, name="broken")}),
    )
    put_git(tmp_path / "bin", '[ "$1" = archive ] && sleep 4', monkeypatch)
    # 実行
    run = start_run(sample, broken, settings_extra="timeouts: {git_archive_sec: 1}\n")
    served = _source_status(run, "sample")
    excluded = _source_status(run, "broken")
    # 検証
    assert served["status"] == "serving"
    assert excluded["status"] == "not_served"
    assert excluded["errors"] == ["converters[0]: スクリプト scripts/missing.py が見つかりません"]


# 一時的な失敗のテストで、合図の前から繰り返す再試行の最初の間隔の秒数
RETRY_SEC = 0.1
# 合図の前の 2 回の要求が終わるまで、再試行が始まらない間隔の秒数
RETRY_AFTER_REQUESTS_SEC = 5
CHECK_VALIDATOR = "validators:\n  - id: check\n    run: [python3, scripts/check.py]\n"


def _is_top_level(args: list[str]) -> bool:
    """リポジトリの直下を求める git の呼び出しか。"""
    return args[:2] == ["rev-parse", "--show-toplevel"]


def _is_top_level_of_default_ref(args: list[str]) -> bool:
    """`default_ref` の設定を読み込む処理が、リポジトリの直下を求める git の呼び出しか。"""
    callers = {frame.name for frame in traceback.extract_stack()}
    return _is_top_level(args) and "read_default_ref_config" in callers


def _is_commit(args: list[str]) -> bool:
    """リビジョンを commit に解く git の呼び出しか。"""
    return args[:2] == ["rev-parse", "--verify"]


def _is_content(args: list[str]) -> bool:
    """commit のファイルの内容を取得する git の呼び出しか。"""
    return args[0] == "show" and ":" in args[-1]


def _is_config_content(args: list[str]) -> bool:
    """commit の配信元の設定の内容を取得する git の呼び出しか。"""
    return _is_content(args) and args[-1].endswith(":project-index.yaml")


def _is_script_entry(args: list[str]) -> bool:
    """commit にスクリプトがあるかを確認する git の呼び出しか。"""
    return "ls-tree" in args


def _kinds_config(*kinds: str) -> str:
    """種類 `kinds` のみを持つ sample の設定を作る。"""
    rows = "".join(_kind_row(kind) for kind in kinds)
    return f"name: sample\ndefault_ref: develop\ndocuments:\n{rows}"


def _described_kinds(env: ServerEnv) -> list[str]:
    """`describe(source: sample)` の種類の ID を並べる。"""
    result = env.call("describe", cwd=str(env.folders["sample"]), source="sample", format="json")
    assert not result.is_error
    return [str(kind["id"]) for kind in objects(result.data["kinds"])]


@pytest.mark.parametrize(
    "storage", [pytest.param(None, id="omitted"), pytest.param("git", id="git")]
)
@pytest.mark.parametrize(
    "matches",
    [
        pytest.param(_is_top_level, id="top_level"),
        pytest.param(_is_top_level_of_default_ref, id="top_level_of_default_ref"),
        pytest.param(_is_commit, id="commit"),
        pytest.param(_is_config_content, id="config_content"),
        pytest.param(_is_script_entry, id="script_entry"),
    ],
)
def test_normal_when_source_recovered_after_git_timeout(
    matches: Callable[[list[str]], bool],
    storage: str | None,
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    time_out_git: TimeOutGit,
    commit_all: Callable[..., str],
) -> None:
    """git の時間切れで読み込めなかった配信元を、`reload` なしで配信に戻す（正常系）。"""
    # 準備
    sample = make_source(
        "sample",
        sample_files(
            **{
                "project-index.yaml": _kinds_config("kind_a") + CHECK_VALIDATOR,
                "scripts/check.py": "print('[]')\n",
            }
        ),
        storage=storage,
    )
    # ディスクの設定は commit せず、default_ref の設定と違う種類にする
    (sample.folder / "project-index.yaml").write_text(_kinds_config("kind_disk"), encoding="utf-8")
    notes = make_source("notes")
    timeouts = time_out_git(
        lambda args, cwd: cwd == sample.folder and matches(args), interval=RETRY_SEC
    )
    # 実行
    env = start_run(sample, notes).env
    failed = env.call("search_docs", cwd=str(sample.folder), source="sample")
    found = env.call("search_docs", cwd=str(notes.folder), source="notes", view="ids")
    loading = env.call_admin("status", format="json").data["loading"]
    timeouts.finish()
    wait_for(
        lambda: env.source_statuses()["sample"]["status"] == "serving",
        "sample が配信に戻らなかった",
    )
    recovered = _described_kinds(env)
    wait_for(
        lambda: env.source_statuses()["sample"].get("sync") is not None,
        "sample の裏の検査が済まなかった",
    )
    synced = env.source_statuses()["sample"]
    commit_all(
        sample.folder, {"project-index.yaml": _kinds_config("kind_a", "kind_b") + CHECK_VALIDATOR}
    )
    updated = _described_kinds(env)
    # 検証
    assert failed.is_error
    assert failed.text.startswith("SourceNotServedError")
    assert "timeouts.git_sec を超えたため止めました" in failed.text
    assert "自動で再試行します" in failed.text
    assert not found.is_error
    assert "doc-1" in found.text
    assert loading is False
    assert recovered == ["kind_a"]
    assert dig(synced, "sync", "unindexed_files") == 0
    assert updated == ["kind_a", "kind_b"]


def test_normal_when_excluded_row_recovered_after_schema_timeout(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    time_out_git: TimeOutGit,
) -> None:
    """参照先の git の時間切れで除外した行を、`reload` なしで配信に戻す（正常系）。"""
    # 準備
    sample = make_source("sample", shared_ref_files("sample", "specs", "notes"))
    shared = make_source("shared", enabled=False)
    timeouts = time_out_git(lambda _args, cwd: cwd == shared.folder, interval=RETRY_SEC)
    # 実行
    env = start_run(sample, shared).env
    before = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    timeouts.finish()
    wait_for(
        lambda: env.source_statuses()["sample"].get("excluded_rows") is None,
        "除外した行が配信に戻らなかった",
    )
    after = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    # 検証
    assert not before.is_error
    assert "rules-1" in before.text
    assert "specs-1" not in before.text
    assert "notes-1" not in before.text
    assert len([call for call in timeouts.calls if call.thread != RETRY_THREAD]) == 1
    assert "rules-1" in after.text
    assert "specs-1" in after.text
    assert "notes-1" in after.text


def test_normal_when_rebuild_fails_transiently(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    time_out_git: TimeOutGit,
    commit_all: Callable[..., str],
) -> None:
    """組み立て直しが時間切れになっても前の設定で配信を続け、要求を再試行で待たせない（正常系）。"""
    # 準備
    sample = make_source("sample", sample_files(**{"project-index.yaml": _kinds_config("kind_a")}))
    timeouts = time_out_git(
        lambda args, _cwd: _is_content(args), interval=RETRY_AFTER_REQUESTS_SEC, started=False
    )
    env = start_run(sample).env
    env.wait_background()
    commit_all(sample.folder, {"project-index.yaml": _kinds_config("kind_a", "kind_b")})
    timeouts.start()
    # 実行
    first = _described_kinds(env)
    first_calls = len(timeouts.calls)
    second = _described_kinds(env)
    second_calls = len(timeouts.calls)
    before = env.source_statuses()["sample"]
    timeouts.finish()
    wait_for(
        lambda: env.source_statuses()["sample"].get("retry_reason") is None,
        "sample を再試行で組み立て直さなかった",
    )
    after = _described_kinds(env)
    # 検証
    assert first == ["kind_a"]
    assert second == ["kind_a"]
    assert first_calls == 1
    assert second_calls == 1
    assert before["status"] == "serving"
    assert after == ["kind_a", "kind_b"]


def test_normal_when_retry_finds_violation(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    time_out_git: TimeOutGit,
    hook_load_source: Callable[[LoadHook], None],
) -> None:
    """再試行の結果が設定の違反の場合は、違反の理由に差し替えて再試行を中止する（正常系）。"""
    # 準備
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG})
    timeouts = time_out_git(lambda _args, cwd: cwd == broken.folder, interval=RETRY_SEC)
    loads: list[LoadResult] = []

    def load(_entry: SourceEntry, original: Callable[[], LoadResult]) -> LoadResult:
        loads.append(original())
        # 時間切れにするのは 1 回目の読み込みのみ
        timeouts.finish()
        return loads[-1]

    hook_load_source(load)
    # 実行
    env = start_run(broken).env
    wait_for(
        lambda: env.source_statuses()["broken"].get("retry_reason") is None,
        "broken の再試行が中止されなかった",
    )
    time.sleep(RETRY_SEC * 3)
    status = env.source_statuses()["broken"]
    # 検証
    assert loads[0][1].retry_reason is not None
    assert len(loads) == 2
    assert status["status"] == "not_served"
    assert any("documents[0].paths" in error for error in strings(status["errors"]))
    assert not any("一時的な理由" in error for error in strings(status["errors"]))
    assert "retry_reason" not in status


def _settings_version(env: ServerEnv) -> str:
    """端末の設定の API で、今の端末の設定のバージョンを取得する。"""
    return cast("str", env.client.get("/settings/sources").json()["version"])


def _delete_sample(env: ServerEnv) -> int:
    """sample の行を削除し、応答のステータスコードを返す。"""
    url = f"/settings/sources/sample?expectedVersion={_settings_version(env)}"
    return env.client.delete(url).status_code


def _disable_sample(env: ServerEnv) -> int:
    """sample の行を無効にし、応答のステータスコードを返す。"""
    return env.client.patch(
        "/settings/sources/sample",
        json={"expectedVersion": _settings_version(env), "source": {"enabled": False}},
    ).status_code


def _move_sample_config(env: ServerEnv) -> int:
    """sample の行の `config` を、`alt/` の設定に変更し、応答のステータスコードを返す。"""
    config = str(env.folders["sample"] / "alt" / "project-index.yaml")
    return env.client.patch(
        "/settings/sources/sample",
        json={"expectedVersion": _settings_version(env), "source": {"config": [config]}},
    ).status_code


@pytest.mark.parametrize(
    ("change", "statuses", "searched_text"),
    [
        pytest.param(_delete_sample, {"notes": "serving"}, "Error", id="delete"),
        pytest.param(
            _disable_sample,
            {"sample": "disabled", "notes": "serving"},
            "SourceNotServedError",
            id="disable",
        ),
        pytest.param(
            _move_sample_config,
            {"sample": "serving", "notes": "serving"},
            "doc-9",
            id="config",
        ),
    ],
)
def test_normal_when_row_changed_during_retry(
    change: Callable[[ServerEnv], int],
    statuses: dict[str, str],
    searched_text: str,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    time_out_git: TimeOutGit,
    hook_load_source: Callable[[LoadHook], None],
) -> None:
    """再試行の読み込み中に行が変更・無効化・削除された場合は、読み込んだ結果を破棄する（正常系）。"""
    # 準備
    sample = make_source(
        "sample",
        sample_files(
            **{
                "alt/project-index.yaml": sample_config(),
                "alt/schemas/sample.schema.yaml": sample_files()["schemas/sample.schema.yaml"],
                "alt/docs/doc-9.yaml": sample_doc("doc-9", "文書 9"),
            }
        ),
    )
    notes = make_source("notes")
    timeouts = time_out_git(lambda _args, cwd: cwd == sample.folder, interval=RETRY_SEC)
    entered = threading.Event()
    release = threading.Event()
    retried: list[LoadResult] = []

    def load(_entry: SourceEntry, original: Callable[[], LoadResult]) -> LoadResult:
        result = original()
        # 再試行の読み込み: 変更前の設定で読み込んだ結果を、合図まで返さない
        if threading.current_thread().name == RETRY_THREAD and result[0] is not None:
            entered.set()
            release.wait(timeout=LOADING_REQUEST_SEC)
            retried.append(result)
        return result

    hook_load_source(load)
    env = make_server(sample, notes)
    before = env.source_statuses()["sample"]
    timeouts.finish()
    # 実行
    reached = entered.wait(timeout=LOADING_REQUEST_SEC)
    status_code = change(env)
    retried_before = len(retried)
    release.set()
    env.stop_retries()
    after = env.source_statuses()
    searched = env.call("search_docs", cwd=str(sample.folder), source="sample", view="ids")
    # 検証
    assert before["status"] == "not_served"
    assert reached
    assert status_code == 200
    assert retried_before == 0
    assert len(retried) == 1
    assert {source_id: row["status"] for source_id, row in after.items()} == statuses
    assert searched_text in searched.text
    assert "doc-1" not in searched.text
