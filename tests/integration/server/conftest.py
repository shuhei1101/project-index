from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import pytest
from fastapi.testclient import TestClient

from project_index import main as main_module
from project_index.features.history import query as history_query_module
from project_index.features.history import snapshot as snapshot_module
from project_index.features.post_write.judge_pool import JUDGE_PROCESSES
from project_index.features.settings.query import load_terminal_config
from project_index.features.sources import registry as registry_module
from project_index.features.sources import reload_rows as reload_rows_module
from project_index.features.sources import retry_queue as retry_queue_module
from project_index.features.sources import row_check as row_check_module
from project_index.features.sources.registry import SourceRegistry
from project_index.integrations import git as git_module
from project_index.integrations.git import GitError
from project_index.main import build_handlers, start_loading
from project_index.server.app import build_app
from project_index.server.deps import Handlers
from project_index.shared.json_types import YamlObject
from project_index.shared.settings import load_settings
from project_index.shared.timeouts import (
    Timeouts,
    configure_timeouts,
    limit_text,
    timeout_limit,
)
from tests.conftest import objects

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    import httpx
    from fastapi import FastAPI

    from project_index.features.settings.types import SourceEntry, SourceStatus
    from project_index.features.sources.schema_ref import SchemaRefLookup
    from project_index.features.sources.types import ExclusionCheck, ServedSource

LOCAL_BASE_URL = "http://127.0.0.1:8786"
# 読み込みを止めた配信元の合図を待つ上限と、読み込みのスレッドの終わりを待つ上限
LOADING_WAIT_SEC = 60
# 裏の検査とリビジョンの書き出しが済むのを待つ上限（内側の git archive の上限の 60 秒の 1.5 倍）
BACKGROUND_WAIT_SEC = 90
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}

# 裏の再試行のスレッドの名前
RETRY_THREAD = "project-index-source-retry"
# テストの間に再試行が始まらない間隔の秒数
NO_RETRY_SEC = 3600

LOADED_LOG = "文書を読み込んだ（place=worktree"

SAMPLE_SCHEMA = """\
type: object
title: サンプル
properties:
  id:
    type: string
    title: ID
  name:
    type: string
    title: 名前
  description:
    type: string
    title: 概要
  weight:
    type: integer
    title: 重み
  tags:
    type: array
    title: タグ
    items:
      type: string
  related:
    type: array
    title: 関連
    items:
      type: object
      properties:
        to:
          type: string
        type:
          type: string
      required: [to, type]
  items:
    type: array
    title: 項目
    x-heading: 項目
    items:
      type: object
      properties:
        key:
          type: string
          title: キー
        label:
          type: string
          title: 名称
        notes:
          type: string
          title: 備考
required: [id, name]
"""


@dataclass(frozen=True)
class ToolResult:
    """MCP のツールの呼び出し結果。"""

    is_error: bool
    text: str
    structured: YamlObject | None

    @property
    def data(self) -> YamlObject:
        """本文を JSON として読んだ値を返す（ツールの本文は JSON のオブジェクト）。"""
        return cast("YamlObject", json.loads(self.text))


@dataclass
class SourceSpec:
    """端末の設定に並べる配信元 1 つ（フォルダと権限）。"""

    id: str
    folder: Path
    config: list[Path]
    scope_read: list[Path]
    scope_write: list[Path] | None = None
    enabled: bool = True
    outside_read: bool | None = None
    # 端末の設定の行の `storage.type`。None は行に書かない
    storage: str | None = None
    # False のときは端末の設定の行に `id` を書かず、配信元の設定の `name` を ID にする
    with_id: bool = True
    # 端末の設定の行の `direct_commit.scope`・`direct_commit.kinds`。None は行に書かない
    direct_commit_scope: list[Path] | None = None
    direct_commit_kinds: dict[str, list[Path]] | None = None
    # 端末の設定の行の `direct_commit.write_api_kinds`。None は行に書かない
    direct_commit_write_api_kinds: list[str] | None = None
    # 端末の設定の行の `direct_commit.write_api_config`。None は行に書かない
    direct_commit_write_api_config: bool | None = None
    # 端末の設定の行の `direct_commit.on_conflict.command`。None は行に書かない
    direct_commit_on_conflict: list[str] | None = None


@dataclass
class ServerEnv:
    """端末の設定から起動したアプリと、呼び出しの道具。"""

    root: Path
    settings_path: Path
    state_dir: Path
    handlers: Handlers
    client: TestClient
    folders: dict[str, Path] = field(default_factory=dict[str, Path])
    settings_extra: str = ""

    def rewrite_settings(self, *specs: SourceSpec) -> None:
        """起動後に端末の設定の `sources` を手で書き換えたことにする（配信元は再読み込みしない）。"""
        self.settings_path.write_text(
            _settings_text(self.root, self.state_dir, list(specs), self.settings_extra),
            encoding="utf-8",
        )

    def wait_background(self) -> None:
        """裏の検査・リビジョンの書き出し・書き出しの削除が済むまで待つ（上限を超えたら AssertionError）。"""
        deadline = time.monotonic() + BACKGROUND_WAIT_SEC
        snapshots = self.handlers.snapshots
        while self.handlers.checks.checking or snapshots.exporting or snapshots.pruning:
            if time.monotonic() > deadline:
                message = (
                    "裏の検査・リビジョンの書き出し・書き出しの削除が上限の時間までに済まなかった"
                )
                raise AssertionError(message)
            time.sleep(0.05)

    def stop_retries(self) -> None:
        """配信元の再試行を終え、実行中の再試行が結果を反映するか破棄するまで待つ。"""
        self.handlers.registry.stop_retries()
        for thread in threading.enumerate():
            if thread.name == RETRY_THREAD:
                thread.join(timeout=BACKGROUND_WAIT_SEC)

    def source_statuses(self) -> dict[str, YamlObject]:
        """管理の MCP の `status` の配信元の行を、ID ごとに返す。"""
        status = self.call_admin("status", format="json").data
        return {str(row["id"]): row for row in objects(status["sources"])}

    def call(self, name: str, **arguments: object) -> ToolResult:
        """`/mcp` のツールを HTTP で呼ぶ。"""
        return self._call("/mcp/", name, arguments)

    def call_admin(self, name: str, **arguments: object) -> ToolResult:
        """`/_admin/mcp` のツールを HTTP で呼ぶ。"""
        return self._call("/_admin/mcp/", name, arguments)

    def tool_names(self) -> list[str]:
        """`/mcp` のツールの名前を並べる。"""
        response = self.client.post(
            "/mcp/",
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        return [tool["name"] for tool in response.json()["result"]["tools"]]

    def _call(self, path: str, name: str, arguments: dict[str, object]) -> ToolResult:
        """JSON-RPC の `tools/call` を送って結果を読む。"""
        response = self.client.post(
            path,
            headers=MCP_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        result = response.json()["result"]
        return ToolResult(
            is_error=bool(result.get("isError")),
            text="".join(part["text"] for part in result["content"] if part["type"] == "text"),
            structured=result.get("structuredContent"),
        )


def loaded_logs(caplog: pytest.LogCaptureFixture, worktree: Path) -> list[str]:
    """ワークツリーの文書を読み込んだログの行のうち、`worktree` のものを返す。"""
    return [
        record.getMessage()
        for record in caplog.records
        if LOADED_LOG in record.getMessage() and str(worktree) in record.getMessage()
    ]


@dataclass(frozen=True)
class LoadedCounts:
    """`文書を読み込んだ` のログの件数の合計。"""

    rows: int
    parsed: int
    stored: int
    shared: int


def loaded_counts(
    caplog: pytest.LogCaptureFixture, *, source: str = "", path: str = ""
) -> LoadedCounts:
    """`文書を読み込んだ` のログのうち、配信元の ID と場所のパスが一致する行の件数を合計する（省くと全て）。"""
    pattern = re.compile(
        rf"文書を読み込んだ（place=\w+ source={re.escape(source) or '.*?'} path={re.escape(path) or '.*?'}"
        r" parsed=(\d+) stored=(\d+) shared=(\d+) sec="
    )
    found = [
        [int(value) for value in match.groups()]
        for match in (pattern.search(record.getMessage()) for record in caplog.records)
        if match is not None
    ]
    parsed, stored, shared = (sum(row[index] for row in found) for index in range(3))
    return LoadedCounts(len(found), parsed, stored, shared)


# 解析結果の保存先のファイル（状態のフォルダからのパス）
PARSE_STORE = "parse-store.sqlite3"


def read_parse_store(state_dir: Path, sql: str, *values: object) -> list[tuple[object, ...]]:
    """解析結果の保存先を別の接続で開き、SQL の結果の行を返す（変更は commit する）。"""
    with closing(sqlite3.connect(state_dir / PARSE_STORE)) as connection, connection:
        return connection.execute(sql, values).fetchall()


@contextmanager
def lock_parse_store(state_dir: Path) -> Generator[None]:
    """別の接続で解析結果の保存先の書き込みのロックを取得し、抜けるときに解放する。"""
    with closing(sqlite3.connect(state_dir / PARSE_STORE, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        yield
        connection.execute("ROLLBACK")


def store_logs(caplog: pytest.LogCaptureFixture, prefix: str) -> list[tuple[int, str]]:
    """本文が `prefix` で始まるログの行の、レベルと本文を返す。"""
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith(prefix)
    ]


def put_git(folder: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`body` を実行してから本物の git を実行する `git` のスクリプトを、PATH の先頭に置く。"""
    real = shutil.which("git")
    assert real is not None
    folder.mkdir(parents=True)
    script = folder / "git"
    script.write_text(f'#!/bin/sh\n{body}\nexec "{real}" "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def sample_config(
    extra: str = "", *, name: str = "sample", description: str = "", version: str = ""
) -> str:
    """文書の種類 `sample` を 1 つ持つ配信元の設定の YAML を作る。"""
    description_line = f"description: {description}\n" if description else ""
    version_line = f'version: "{version}"\n' if version else ""
    return (
        f"{version_line}"
        f"name: {name}\n"
        f"{description_line}"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: sample\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        f"{extra}"
    )


def sample_doc(doc_id: str, name: str, **fields: object) -> str:
    """`sample` の種類の文書の YAML を作る。"""
    lines = [f"id: {doc_id}", f"name: {name}"]
    for key, value in fields.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def sample_files(**overrides: str) -> dict[str, str]:
    """文書 2 件（doc-1・doc-2）と設定・スキーマの、配信元のファイル一式を返す。"""
    files = {
        "project-index.yaml": sample_config(),
        "schemas/sample.schema.yaml": SAMPLE_SCHEMA,
        "docs/doc-1.yaml": sample_doc("doc-1", "文書 1", description="1 件目", tags=["a"]),
        "docs/doc-2.yaml": sample_doc("doc-2", "文書 2", description="2 件目", tags=["a", "b"]),
    }
    files.update(overrides)
    return files


# `documents[1]`（種類 `specs`）の `schema` が YAML として読み込めない配信元 partial の設定
PARTIAL_CONFIG = (
    "name: partial\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [rules/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "  - id: specs\n"
    "    paths: [specs/*.yaml]\n"
    "    schema: schemas/broken.schema.yaml\n"
)


def partial_files() -> dict[str, str]:
    """`rules`・`specs` の文書を 1 件ずつ持ち、`specs` の行のスキーマだけが読み込めない配信元のファイル一式を返す。"""
    return {
        "project-index.yaml": PARTIAL_CONFIG,
        "schemas/sample.schema.yaml": SAMPLE_SCHEMA,
        "schemas/broken.schema.yaml": "type: [object\n",
        "rules/rule-1.yaml": sample_doc("rule-1", "規約 1"),
        "specs/spec-1.yaml": sample_doc("spec-1", "仕様 1"),
    }


@pytest.fixture
def partial_file_set() -> Callable[[], dict[str, str]]:
    """`specs` の行のスキーマだけが読み込めない配信元のファイル一式を作る関数を返す。"""
    return partial_files


def shared_ref_files(name: str, *kinds: str) -> dict[str, str]:
    """自分のスキーマの種類 `rules` と、配信元 shared のスキーマを参照する種類 `kinds` の文書を 1 件ずつ持つ配信元のファイル一式を返す。"""
    rows = "".join(
        f"  - id: {kind}\n"
        f"    paths: [{kind}/*.yaml]\n"
        "    schema: {source: shared, path: schemas/sample.schema.yaml, ref: develop}\n"
        for kind in kinds
    )
    config = (
        f"name: {name}\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: rules\n"
        "    paths: [rules/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        f"{rows}"
    )
    return {
        "project-index.yaml": config,
        "schemas/sample.schema.yaml": SAMPLE_SCHEMA,
        **{f"{kind}/{kind}-1.yaml": sample_doc(f"{kind}-1", kind) for kind in ("rules", *kinds)},
    }


def note_direct_commit_files(name: str) -> dict[str, str]:
    """文書の種類 `note` と、`note` の直コミットを許可する `direct_commit` を持つ配信元のファイル一式を返す。"""
    config = (
        f"name: {name}\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: note\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "direct_commit:\n"
        "  branch: develop\n"
        "  kinds: [note]\n"
    )
    return sample_files(**{"project-index.yaml": config})


# `/project-index:setup` が配信元にコピーする管理用の YAML のスキーマ
FILES_SCHEMA_TEMPLATE = Path(__file__).parents[3] / "templates" / "files.schema.yaml"

FILES_ROW = (
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def sample_sync_files(unindexed: int = 1, *, version: str = "3") -> dict[str, str]:
    """管理用の YAML に無いファイルを `unindexed` 件持つ、配信元のファイル一式を返す。"""
    files = sample_files(**{"project-index.yaml": sample_config(FILES_ROW, version=version)})
    files["schemas/files.schema.yaml"] = FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8")
    files["src/files.yaml"] = "files:\n  - path: a.py\n"
    files["src/a.py"] = "a = 1\n"
    files.update({f"src/extra{index}.py": "x = 1\n" for index in range(unindexed)})
    return files


ALIAS_ROWS = (
    "  - id: terms\n"
    "    paths: [terms/*.yaml]\n"
    "    schema: schemas/term.schema.yaml\n"
    "    alias_type: term\n"
    "  - id: refs\n"
    "    paths: [refs/*.yaml]\n"
    "    schema: schemas/term.schema.yaml\n"
    "    alias_type: doc\n"
)
TERM_SCHEMA = "title: 用語\ntype: object\n"
# 数値の `aliases` を持ち、エイリアスのキーに違反する用語
BROKEN_TERM = "id: broken\nname: 壊れた用語\ndescription: 型の違う別名\naliases: 3\n"


def alias_files(extra: str = "", *, broken: bool = False, **overrides: str) -> dict[str, str]:
    """用語「作業範囲」と文書の別名「設定のリファレンス」を持つ配信元のファイル一式を返す。

    `extra` は設定の YAML の `documents` の後ろに続ける。`broken` は「壊れた用語」を置くか。
    """
    files = sample_files(
        **{
            "project-index.yaml": sample_config(ALIAS_ROWS + extra),
            "schemas/term.schema.yaml": TERM_SCHEMA,
            "terms/scope.yaml": (
                "id: scope\n"
                "name: 作業範囲\n"
                "description: 触ってよい範囲\n"
                "aliases: [scope, 担当範囲]\n"
                "avoid: [担当領域]\n"
            ),
            "refs/settings.yaml": (
                "id: settings\n"
                "name: 設定のリファレンス\n"
                "description: 設定のキーの一覧\n"
                "aliases: [settings]\n"
            ),
        }
    )
    if broken:
        files["terms/broken.yaml"] = BROKEN_TERM
    files.update(overrides)
    return files


@pytest.fixture
def alias_file_set() -> Callable[..., dict[str, str]]:
    """エイリアスの行を持つ配信元のファイル一式を作る関数を返す。"""
    return alias_files


NESTED_ROW = (
    "  - id: nested\n"
    "    paths: [nested/*.yaml]\n"
    "    schema: nested.schema.yaml\n"
    "    metadata:\n"
    '      related: "**.refs[]"\n'
)
NESTED_SCHEMA = (
    "type: object\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  refs: {type: array}\n"
    "  functions:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        refs: {type: array}\n"
)


def nested_files(n1: str) -> dict[str, str]:
    """`related: "**.refs[]"` の行と、本文が `n1` の n1・refs を持たない n2・n3 の配信元のファイル一式を返す。"""
    return sample_files(
        **{
            "project-index.yaml": sample_config(NESTED_ROW),
            "nested.schema.yaml": NESTED_SCHEMA,
            "nested/n1.yaml": n1,
            "nested/n2.yaml": "id: n2\nname: n2\n",
            "nested/n3.yaml": "id: n3\nname: n3\n",
        }
    )


@pytest.fixture
def sample_sync_file_set() -> Callable[..., dict[str, str]]:
    """管理用の YAML に無いファイルを持つ配信元のファイル一式を作る関数を返す。"""
    return sample_sync_files


@pytest.fixture
def nested_file_set() -> Callable[..., dict[str, str]]:
    """最上位と入れ子の refs を `**.refs[]` でまとめる配信元のファイル一式を作る関数を返す。"""
    return nested_files


@pytest.fixture
def sample_config_text() -> Callable[..., str]:
    """配信元の設定の YAML を作る関数を返す。"""
    return sample_config


@pytest.fixture
def sample_doc_text() -> Callable[..., str]:
    """`sample` の種類の文書の YAML を作る関数を返す。"""
    return sample_doc


@pytest.fixture
def sample_file_set() -> Callable[..., dict[str, str]]:
    """配信元のファイル一式を作る関数を返す。"""
    return sample_files


@pytest.fixture
def make_source(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[..., SourceSpec]:
    """配信元のフォルダ（git リポジトリか Git 管理外）を作って端末の設定に並べる情報を返す関数を返す。"""

    def _make(
        source_id: str,
        files: dict[str, str] | None = None,
        *,
        git: bool = True,
        config_names: tuple[str, ...] = ("project-index.yaml",),
        scope_read: list[Path] | None = None,
        scope_write: list[Path] | None = None,
        enabled: bool = True,
        date: str | None = None,
        outside_read: bool | None = None,
        branch: str = "develop",
        storage: str | None = None,
    ) -> SourceSpec:
        content = files if files is not None else sample_files()
        if git:
            folder = git_repo(content, name=source_id, branch=branch, date=date)
        else:
            folder = tmp_path / source_id
            write_files(folder, content)
        return SourceSpec(
            id=source_id,
            folder=folder,
            config=[folder / name for name in config_names],
            scope_read=scope_read if scope_read is not None else [folder],
            scope_write=scope_write,
            enabled=enabled,
            outside_read=outside_read,
            storage=storage,
        )

    return _make


# ローカル運用の配信元の設定（`default_ref` を持たず、追加するファイルを全て `*.local.*` の名前にする）
LOCAL_CONFIG = (
    "name: company\n"
    "documents:\n"
    "  - id: src\n"
    "    paths: [files.local.yaml]\n"
    "    schema: schemas/files.schema.local.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
    "    validators: [check]\n"
    "validators:\n"
    "  - id: check\n"
    "    run: [python3, scripts/check.local.py]\n"
)
LOCAL_FILES = {
    "project-index.local.yaml": LOCAL_CONFIG,
    "schemas/files.schema.local.yaml": FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"),
    "files.local.yaml": "files:\n  - path: src/app.py\n    name: アプリの入口\n",
    "scripts/check.local.py": "import sys\nsys.stdin.read()\nprint('[]')\n",
}


@pytest.fixture
def make_local_source(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[..., SourceSpec]:
    """`src/app.py` を commit したリポジトリに `*.local.*` のファイルを commit せずに置き、disk の配信元の行を返す関数を返す。"""

    def _make(source_id: str = "company", *, storage: str | None = "disk") -> SourceSpec:
        folder = git_repo({"src/app.py": "print('app')\n"}, name=source_id)
        write_files(folder, LOCAL_FILES)
        return SourceSpec(
            id=source_id,
            folder=folder,
            config=[folder / "project-index.local.yaml"],
            scope_read=[folder],
            storage=storage,
        )

    return _make


def _source_lines(spec: SourceSpec) -> list[str]:
    """端末の設定の `sources[]` の 1 行の YAML の行を組み立てる。"""
    lines = [f"  - id: {spec.id}"] if spec.with_id else ["  -"]
    lines.append("    config:")
    lines.extend(f"      - {path}" for path in spec.config)
    if not spec.enabled:
        lines.append("    enabled: false")
    if spec.outside_read is not None:
        lines.append(f"    outside_read: {str(spec.outside_read).lower()}")
    if spec.storage is not None:
        lines.extend(["    storage:", f"      type: {spec.storage}"])
    lines.extend(["    scope:", "      read:"])
    lines.extend(f"        - {path}" for path in spec.scope_read)
    if spec.scope_write is not None:
        lines.append("      write:")
        lines.extend(f"        - {path}" for path in spec.scope_write)
    lines.extend(_direct_commit_lines(spec))
    return lines


def _direct_commit_lines(spec: SourceSpec) -> list[str]:
    """端末の設定の行の `direct_commit` の YAML の行を組み立てる（無ければ空）。"""
    if spec.direct_commit_scope is None and spec.direct_commit_kinds is None:
        return []
    lines = ["    direct_commit:", "      scope:"]
    lines.extend(f"        - {path}" for path in spec.direct_commit_scope or [])
    lines.extend(_direct_commit_kinds_lines(spec))
    lines.extend(_direct_commit_option_lines(spec))
    return lines


def _direct_commit_kinds_lines(spec: SourceSpec) -> list[str]:
    """`direct_commit.kinds` の YAML の行を組み立てる（無いか空なら空）。"""
    if not spec.direct_commit_kinds:
        return []
    lines = ["      kinds:"]
    for kind, paths in spec.direct_commit_kinds.items():
        lines.append(f"        {kind}:")
        lines.extend(f"          - {path}" for path in paths)
    return lines


def _direct_commit_option_lines(spec: SourceSpec) -> list[str]:
    """`direct_commit` の `write_api_kinds`・`write_api_config`・`on_conflict` の YAML の行を組み立てる（指定したものだけ）。"""
    lines: list[str] = []
    if spec.direct_commit_write_api_kinds is not None:
        lines.append("      write_api_kinds:")
        lines.extend(f"        - {kind}" for kind in spec.direct_commit_write_api_kinds)
    if spec.direct_commit_write_api_config is not None:
        lines.append(f"      write_api_config: {str(spec.direct_commit_write_api_config).lower()}")
    if spec.direct_commit_on_conflict is not None:
        # コマンドの引数は JSON の文字列にして、YAML の flow の並びとして読ませる
        command = ", ".join(json.dumps(item) for item in spec.direct_commit_on_conflict)
        lines.extend(["      on_conflict:", f"        command: [{command}]"])
    return lines


# 停止の待ちを短くする端末の設定（応答の上限を最小の 17 秒にし、それに合わせてほかの上限を収める）
SHORT_TIMEOUTS = (
    "timeouts: {docs_mcp_response_sec: 17, docs_mcp_write_deadline_sec: 11, source_load_sec: 1, "
    "write_api_response_sec: 17, write_api_write_deadline_sec: 1, script_sec: 4}"
)


def _settings_text(root: Path, state_dir: Path, specs: list[SourceSpec], extra: str) -> str:
    """端末の設定の YAML を組み立てる。"""
    lines = [
        'version: "2"',
        f"clone: {root / 'clone'}",
        f"state_dir: {state_dir}",
        extra.rstrip("\n"),
        "sources:" if specs else "sources: []",
    ]
    for spec in specs:
        lines.extend(_source_lines(spec))
    return "\n".join(line for line in lines if line != "") + "\n"


# ほかの配信元から参照されるスキーマの配信元（タグ `v1` の後の commit で書き換える）
NOTE_SCHEMA_V1 = (
    "title: note\n"
    "type: object\n"
    "required: [id]\n"
    "properties:\n"
    "  id:\n"
    "    type: string\n"
    "  name:\n"
    "    type: string\n"
    "  body:\n"
    "    $ref: common.schema.yaml#/$defs/text\n"
)
COMMON_SCHEMA_V1 = "$defs:\n  text:\n    type: string\n"
SCHEMAS_CONFIG = (
    "name: schemas\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [notes/*.yaml]\n"
    "    schema: schemas/note.schema.yaml\n"
)


@pytest.fixture
def make_schemas_source(
    make_source: Callable[..., SourceSpec],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> Callable[..., SourceSpec]:
    """タグ `v1` のスキーマを持ち、その後の commit で `after` のファイルに書き換えた配信元 schemas を作る関数を返す。"""

    def _make(after: dict[str, str], *, config: str = SCHEMAS_CONFIG) -> SourceSpec:
        spec = make_source(
            "schemas",
            {
                "project-index.yaml": config,
                "schemas/note.schema.yaml": NOTE_SCHEMA_V1,
                "schemas/common.schema.yaml": COMMON_SCHEMA_V1,
            },
        )
        run_git(spec.folder, "tag", "v1")
        # 書き換えるファイルが無ければ、タグの commit のままにする
        if after:
            commit_all(spec.folder, after)
        return spec

    return _make


def ref_config(name: str, rows: list[dict[str, str]]) -> str:
    """`documents[].schema` でほかの配信元のスキーマを指す行を並べた配信元の設定の YAML を作る。"""
    lines = [f"name: {name}", "documents:"]
    for index, row in enumerate(rows):
        lines.extend(
            [
                f"  - id: note{index or ''}",
                f"    paths: [notes{index or ''}/*.yaml]",
                "    schema:",
                f"      source: {row['source']}",
                f"      path: {row['path']}",
                f"      ref: {row['ref']}",
            ]
        )
    return "\n".join(lines) + "\n"


@pytest.fixture
def ref_config_text() -> Callable[..., str]:
    """ほかの配信元のスキーマを指す行を並べた配信元の設定の YAML を作る関数を返す。"""
    return ref_config


# 組み込みの配信元が配信する行と、配信しない行（`src`）を持つクローンの設定。
# 3 つの行の `schema` は、配信していない knowledge の配信元を指す
BUILTIN_CLONE_CONFIG = """\
version: "3"
name: project-index
documents:
  - id: guide
    paths: [docs/guide/*/*.yaml]
    schema: {source: knowledge, path: schemas/guide.schema.yaml, ref: design-schemas/v14.1.0}
    converter: guide-markdown
  - id: agent_flow
    paths: [docs/agent-flow/*.yaml]
    schema:
      source: knowledge
      path: schemas/design/agent_flow.schema.yaml
      ref: design-schemas/v14.1.0
  - id: flowchart
    paths: [docs/flowchart/*.yaml]
    schema: {source: knowledge, path: schemas/flowchart.schema.yaml, ref: design-schemas/v14.1.0}
  - id: src
    paths: [src/files.yaml]
    schema: templates/files.schema.yaml
    records: files
    body_file: path
converters:
  - id: guide-markdown
    run: [python3, scripts/guide_markdown.py]
"""


@pytest.fixture
def make_builtin_clone(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> Callable[[], Path]:
    """端末の設定の `clone`（`{tmp}/clone`）に、手順書・エージェントフロー・判定フローチャートを持つクローンを作る関数を返す。"""

    def _make() -> Path:
        clone = tmp_path / "clone"
        write_files(
            clone,
            {
                "project-index.yaml": BUILTIN_CLONE_CONFIG,
                "schemas/builtin-document.schema.yaml": (
                    REPO_ROOT / "schemas" / "builtin-document.schema.yaml"
                ).read_text(encoding="utf-8"),
                "templates/files.schema.yaml": (
                    REPO_ROOT / "templates" / "files.schema.yaml"
                ).read_text(encoding="utf-8"),
                "docs/guide/導入/guide-setup-install.yaml": (
                    "id: guide-setup-install\nname: 導入する\n"
                ),
                "docs/agent-flow/register-source.yaml": (
                    "id: register-source\ntitle: 配信元を登録する手順\n"
                ),
                "docs/flowchart/flowchart-metadata-draft.yaml": (
                    "id: flowchart-metadata-draft\nname: 仮のメタデータの段階\n"
                ),
                "docs/flowchart/flowchart-metadata-related.yaml": (
                    "id: flowchart-metadata-related\nname: 関連の候補\n"
                ),
                "docs/flowchart/flowchart-metadata-alias.yaml": (
                    "id: flowchart-metadata-alias\nname: エイリアスの付与\n"
                ),
                "src/files.yaml": "files:\n- path: app.py\n",
                "src/app.py": "print('app')\n",
            },
        )
        return clone

    return _make


type GitMatch = Callable[[list[str], Path], bool]


@dataclass(frozen=True)
class GitCall:
    """時間切れにした git の呼び出し 1 回。"""

    args: list[str]
    cwd: Path
    # 呼び出したスレッドの名前
    thread: str


@dataclass
class GitTimeouts:
    """指定した git の呼び出しを時間切れにする差し替えと、時間切れにした呼び出しの記録。"""

    calls: list[GitCall] = field(default_factory=list[GitCall])
    active: threading.Event = field(default_factory=threading.Event)

    def start(self) -> None:
        """指定した git の呼び出しを時間切れにし始める。"""
        self.active.set()

    def finish(self) -> None:
        """合図を出し、全ての git の呼び出しを成功させる。"""
        self.active.clear()


class TimeOutGit(Protocol):
    """git の呼び出しの差し替えを始める関数。"""

    def __call__(
        self, matches: GitMatch, *, interval: float, started: bool = True
    ) -> GitTimeouts: ...


@pytest.fixture
def time_out_git(monkeypatch: pytest.MonkeyPatch) -> TimeOutGit:
    """配信元の読み込みの git の呼び出しのうち、指定したもののみを時間切れにし、再試行の間隔を差し替える関数を返す。"""
    real = git_module.run_git

    def _time_out(matches: GitMatch, *, interval: float, started: bool = True) -> GitTimeouts:
        """`interval` は最初の再試行までの秒数。`started` が偽のときは、`start` を呼ぶまで時間切れにしない。"""
        timeouts = GitTimeouts()
        if started:
            timeouts.start()

        def run_git(
            args: Sequence[str],
            *,
            cwd: Path,
            binary: bool = False,
            timeout: float | None = None,
            limit_key: str = "timeouts.git_sec",
        ) -> str | bytes:
            if timeouts.active.is_set() and matches(list(args), cwd):
                timeouts.calls.append(GitCall(list(args), cwd, threading.current_thread().name))
                seconds, key = timeout_limit("git_sec")
                message = f"{limit_text(seconds, key)} を超えたため止めました"
                raise GitError(
                    list(args), -1, message, timed_out=True, limit_sec=seconds, limit_key=key
                )
            return real(args, cwd=cwd, binary=binary, timeout=timeout, limit_key=limit_key)

        for module in (git_module, history_query_module):
            monkeypatch.setattr(module, "run_git", run_git)
        monkeypatch.setattr(retry_queue_module, "RETRY_FIRST_SEC", interval)
        return timeouts

    return _time_out


type LoadResult = tuple[ServedSource | None, SourceStatus]
# 端末の設定の行と、その行の本物の読み込みを受け取り、読み込みの結果を返す関数
type LoadHook = Callable[[SourceEntry, Callable[[], LoadResult]], LoadResult]


@pytest.fixture
def hook_load_source(monkeypatch: pytest.MonkeyPatch) -> Callable[[LoadHook], None]:
    """配信元の読み込み（`load_source`）を、指定した関数を経由するものに差し替える関数を返す。"""
    original = registry_module.load_source

    def _hook(hook: LoadHook) -> None:
        def load(
            entry: SourceEntry,
            *,
            index: int,
            lookup: SchemaRefLookup | None = None,
            unit: Callable[[], AbstractContextManager[None]] | None = None,
            exclusion_check: ExclusionCheck,
        ) -> LoadResult:
            return hook(
                entry,
                lambda: original(
                    entry, index=index, lookup=lookup, unit=unit, exclusion_check=exclusion_check
                ),
            )

        for module in (registry_module, reload_rows_module):
            monkeypatch.setattr(module, "load_source", load)

    return _hook


@pytest.fixture
def make_server(tmp_path: Path) -> Iterator[Callable[..., ServerEnv]]:
    """端末の設定を書いてアプリを起動し、HTTP のテストのクライアントを持つ環境を作る関数を返す。

    後片付けで、作った環境の裏の処理が済むまで待ってからクライアントを閉じ、後のテストへ漏らさない。
    """
    stack = ExitStack()
    created: list[ServerEnv] = []

    def _make(*specs: SourceSpec, settings_extra: str = "") -> ServerEnv:
        state_dir = tmp_path / "state"
        settings_path = tmp_path / "settings.yaml"
        settings_path.write_text(
            _settings_text(tmp_path, state_dir, list(specs), settings_extra), encoding="utf-8"
        )
        terminal = load_terminal_config(settings_path, settings=load_settings())
        configure_timeouts(terminal.timeouts)
        handlers = build_handlers(terminal, load_settings())
        handlers.reload_sources(terminal)
        app = build_app(handlers)
        client = stack.enter_context(
            TestClient(app, base_url=LOCAL_BASE_URL, raise_server_exceptions=False)
        )
        env = ServerEnv(
            root=tmp_path,
            settings_path=settings_path,
            state_dir=state_dir,
            handlers=handlers,
            client=client,
            folders={spec.id: spec.folder for spec in specs},
            settings_extra=settings_extra,
        )
        created.append(env)
        return env

    with stack:
        yield _make
        # 裏の再試行・検査・書き出し・書き出しの削除のスレッドを、後のテストの差し替えに触れる前に終える
        for env in created:
            env.stop_retries()
            env.wait_background()
        configure_timeouts(Timeouts())


@dataclass
class ServerRun:
    """停止した後に、同じ状態のフォルダで起動し直せるアプリ。"""

    env: ServerEnv
    stack: ExitStack
    # 保存先の手入れのスレッド
    upkeep: list[threading.Thread]

    def stop(self) -> None:
        """裏の処理が済むのを待ってから、アプリと裏のスレッドを止めて保存先を閉じる。"""
        self.env.stop_retries()
        self.env.wait_background()
        caches = self.env.handlers.store.caches
        caches.upkeep.stop()
        for thread in self.upkeep:
            thread.join(timeout=BACKGROUND_WAIT_SEC)
        self.stack.close()
        caches.parses.store.database.close()


@pytest.fixture
def start_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., ServerRun]]:
    """`project-index serve` と同じ順で配信元を読み込んだアプリを起動する関数を返す。

    `state` が同じ起動は、状態のフォルダを共有する。前の起動は、呼び出す側が `stop` で止めておく。
    """
    runs: list[ServerRun] = []

    def _start(
        *specs: SourceSpec, state: str = "state", settings_extra: str = "", interval: float = 60
    ) -> ServerRun:
        # プロセスを起動し直した場合と同じく、スキーマの検査の結果をメモリに持たない状態で始める
        monkeypatch.setattr(row_check_module, "_checked", {})
        monkeypatch.setattr(row_check_module, "_unsaved", {})
        state_dir = tmp_path / state
        settings_path = tmp_path / f"settings-{state}.yaml"
        settings_path.write_text(
            _settings_text(tmp_path, state_dir, list(specs), settings_extra), encoding="utf-8"
        )
        terminal = load_terminal_config(settings_path, settings=load_settings())
        configure_timeouts(terminal.timeouts)
        handlers = build_handlers(terminal, load_settings())
        handlers.store.caches.upkeep.interval = interval
        stack = ExitStack()
        stack.callback(handlers.store.caches.budget.stop)
        before = set(threading.enumerate())
        start_loading(handlers).join(timeout=LOADING_WAIT_SEC)
        upkeep = [
            thread
            for thread in threading.enumerate()
            if thread not in before and thread.name == "project-index-parse-upkeep"
        ]
        client = stack.enter_context(
            TestClient(build_app(handlers), base_url=LOCAL_BASE_URL, raise_server_exceptions=False)
        )
        env = ServerEnv(
            root=tmp_path,
            settings_path=settings_path,
            state_dir=state_dir,
            handlers=handlers,
            client=client,
            folders={spec.id: spec.folder for spec in specs},
            settings_extra=settings_extra,
        )
        run = ServerRun(env, stack, upkeep)
        runs.append(run)
        return run

    yield _start
    for run in runs:
        run.stop()
    configure_timeouts(Timeouts())


@dataclass
class LoadingServerEnv:
    """配信元の読み込みを合図まで止めたまま起動したアプリ。"""

    env: ServerEnv
    release: threading.Event
    thread: threading.Thread
    # 読み込みを始めた配信元の ID の順
    order: list[str] = field(default_factory=list[str])
    # 配信元を指す要求の待ちを受け取ったときに立つ
    waiting: threading.Event = field(default_factory=threading.Event)
    # 読み込みを終えた配信元の ID の順
    loaded: list[str] = field(default_factory=list[str])
    # `held` の配信元の読み込みの合図
    hold: threading.Event = field(default_factory=threading.Event)

    def finish(self) -> None:
        """読み込みの合図を出し、読み込みが終わるまで待つ。"""
        self.release.set()
        self.hold.set()
        self.thread.join(timeout=LOADING_WAIT_SEC)


@pytest.fixture
def make_loading_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., LoadingServerEnv]]:
    """配信元の読み込み（`load_source`）を合図まで止めて、裏で読み込みを始めたアプリを作る関数を返す。"""
    stack = ExitStack()
    started: list[LoadingServerEnv] = []
    original = registry_module.load_source

    def _make(
        *specs: SourceSpec,
        blocked: tuple[str, ...] | None = None,
        failing: tuple[str, ...] = (),
        held: tuple[str, ...] = (),
        settings_extra: str = "",
    ) -> LoadingServerEnv:
        """`blocked` は合図まで止める配信元の ID（省くと全て）、`failing` は例外を投げる配信元の ID。

        `held` は `blocked` と別の合図（`hold`）まで止める配信元の ID。
        """
        release = threading.Event()
        hold = threading.Event()
        order: list[str] = []
        loaded: list[str] = []
        waiting = threading.Event()

        def load(
            entry: SourceEntry,
            *,
            index: int,
            lookup: SchemaRefLookup | None = None,
            unit: Callable[[], AbstractContextManager[None]] | None = None,
            exclusion_check: ExclusionCheck,
        ) -> tuple[ServedSource | None, SourceStatus]:
            # `id` を持たない行は、配信元のフォルダの名前で見分ける
            name = entry.id or Path(entry.config[0]).parent.name
            order.append(name)
            if blocked is None or name in blocked:
                release.wait(timeout=LOADING_WAIT_SEC)
            if name in held:
                hold.wait(timeout=LOADING_WAIT_SEC)
            if name in failing:
                msg = f"{name} を読み込めない"
                raise RuntimeError(msg)
            result = original(
                entry, index=index, lookup=lookup, unit=unit, exclusion_check=exclusion_check
            )
            loaded.append(name)
            return result

        for module in (registry_module, reload_rows_module):
            monkeypatch.setattr(module, "load_source", load)

        def make_registry(**kwargs: object) -> SourceRegistry:
            return cast("Callable[..., SourceRegistry]", SourceRegistry)(
                **kwargs, on_waiting=waiting.set
            )

        monkeypatch.setattr(main_module, "SourceRegistry", make_registry)
        state_dir = tmp_path / "state"
        settings_path = tmp_path / "settings.yaml"
        settings_path.write_text(
            _settings_text(tmp_path, state_dir, list(specs), settings_extra), encoding="utf-8"
        )
        terminal = load_terminal_config(settings_path, settings=load_settings())
        configure_timeouts(terminal.timeouts)
        handlers = build_handlers(terminal, load_settings())
        thread = start_loading(handlers)
        stack.callback(handlers.store.caches.budget.stop)
        client = stack.enter_context(
            TestClient(build_app(handlers), base_url=LOCAL_BASE_URL, raise_server_exceptions=False)
        )
        env = ServerEnv(
            root=tmp_path,
            settings_path=settings_path,
            state_dir=state_dir,
            handlers=handlers,
            client=client,
            folders={spec.id: spec.folder for spec in specs},
        )
        loading = LoadingServerEnv(
            env=env,
            release=release,
            thread=thread,
            order=order,
            waiting=waiting,
            loaded=loaded,
            hold=hold,
        )
        started.append(loading)
        return loading

    with stack:
        yield _make
        for loading in started:
            loading.finish()
            # 裏の検査・書き出し・書き出しの削除のスレッドを、後のテストの差し替えに触れる前に終える
            loading.env.wait_background()
    configure_timeouts(Timeouts())


@pytest.fixture
def serve_in_thread() -> Iterator[Callable[[FastAPI, int], None]]:
    """アプリを uvicorn で 127.0.0.1 のポートに待ち受けさせる関数を返す（終了時に止める）。"""
    import uvicorn

    servers: list[tuple[uvicorn.Server, threading.Thread]] = []

    def _serve(app: FastAPI, port: int) -> None:
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        servers.append((server, thread))
        deadline = time.monotonic() + LOADING_WAIT_SEC
        while not server.started:
            assert thread.is_alive(), "uvicorn が待ち受けの前に終わった"
            assert time.monotonic() < deadline, "uvicorn が待ち受けを始めなかった"
            time.sleep(0.05)

    yield _serve
    for server, thread in servers:
        server.should_exit = True
        thread.join(timeout=LOADING_WAIT_SEC)


# 判定の子プロセスの起動・終了を待つ上限
JUDGE_WAIT_SEC = 30
JUDGE_MODULE = b"project_index.features.post_write.judge_worker"


def wait_for(condition: Callable[[], bool], message: str) -> None:
    """条件が真になるまで待つ（上限を超えたら AssertionError）。"""
    deadline = time.monotonic() + JUDGE_WAIT_SEC
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.02)


def _runs_judge(pid: int) -> bool:
    """プロセスが、終了していない判定の子プロセスか（終了したプロセスのコマンドラインは空になる）。"""
    try:
        return JUDGE_MODULE in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


def _parent_of(pid: int) -> int | None:
    """親のプロセスの ID を返す。プロセスが無ければ `None`。"""
    try:
        lines = Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return next(int(line.split()[1]) for line in lines if line.startswith("PPid:"))


def started_judges(parent: int) -> list[int]:
    """`parent` が起動した判定の子プロセスが決まった数になるまで待ち、その ID を返す。"""
    found: list[int] = []

    def ready() -> bool:
        pids = [int(path.name) for path in Path("/proc").iterdir() if path.name.isdigit()]
        found[:] = [pid for pid in pids if _runs_judge(pid) and _parent_of(pid) == parent]
        return len(found) == JUDGE_PROCESSES

    wait_for(ready, "判定の子プロセスが起動しなかった")
    return found


def wait_judges_reaped(pids: list[int]) -> None:
    """動作中の親が、判定の子プロセスの終了を全て回収するまで待つ。

    終了の途中と、終了して回収されていないプロセスも、残っているものとして数える。
    """
    wait_for(
        lambda: not any(Path(f"/proc/{pid}").exists() for pid in pids),
        f"判定の子プロセスが回収されていない: {pids}",
    )


def wait_judges_gone(pids: list[int]) -> None:
    """親が終了した後に、判定の子プロセスが全て終了するまで待つ（回収は確認しない）。"""
    wait_for(
        lambda: not any(_runs_judge(pid) for pid in pids), f"判定の子プロセスが残っている: {pids}"
    )


@pytest.fixture
def add_worktree(run_git: Callable[..., str]) -> Callable[..., Path]:
    """git リポジトリの `.claude/worktrees/{name}` にワークツリーを作り、そのパスを返す関数を返す。"""

    def _add(repo: Path, name: str = "x") -> Path:
        path = repo / ".claude" / "worktrees" / name
        run_git(repo, "worktree", "add", "-b", f"feat/{name}", str(path))
        return path

    return _add


@pytest.fixture
def write_settings(tmp_path: Path) -> Callable[..., Path]:
    """端末の設定の YAML を書いて、そのパスを返す関数を返す。"""

    def _write(*specs: SourceSpec, extra: str = "", name: str = "settings.yaml") -> Path:
        path = tmp_path / name
        path.write_text(
            _settings_text(tmp_path, tmp_path / "state", list(specs), extra), encoding="utf-8"
        )
        return path

    return _write


@pytest.fixture
def free_port() -> Callable[[], int]:
    """今は空いている 127.0.0.1 のポートを返す関数を返す。"""

    def _find() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    return _find


@pytest.fixture
def start_serve() -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """`project-index serve` を子プロセスで起動する関数を返す（終了時に止める）。"""
    processes: list[subprocess.Popen[str]] = []

    def _start(
        settings: Path | None, port: int, *, extra_env: dict[str, str] | None = None
    ) -> subprocess.Popen[str]:
        # settings が None のときは PROJECT_INDEX_CONFIG を渡さず、既定のパスを読ませる
        env = {key: value for key, value in os.environ.items() if key != "PROJECT_INDEX_CONFIG"}
        env["PROJECT_INDEX_PORT"] = str(port)
        if settings is not None:
            env["PROJECT_INDEX_CONFIG"] = str(settings)
        env.update(extra_env or {})
        process = subprocess.Popen(
            [sys.executable, "-m", "project_index", "serve"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        processes.append(process)
        return process

    yield _start
    for process in processes:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()


@pytest.fixture
def wait_until_serving() -> Callable[..., None]:
    """子プロセスが読み取り API で応答するまで待つ関数を返す。"""
    import httpx

    def _wait(process: subprocess.Popen[str], port: int, timeout_sec: float = 30) -> None:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            assert process.poll() is None, "project-index serve が先に終わった"
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/sources", timeout=1)
            except httpx.TransportError:
                time.sleep(0.2)
                continue
            if response.status_code == 200:
                return
        message = "project-index serve が待ち受けを始めなかった"
        raise AssertionError(message)

    return _wait


@pytest.fixture
def migrations_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """移し替えの手順の配置先を一時のフォルダに差し替え、そのフォルダを返す。"""
    root = tmp_path / "migrations"
    root.mkdir()
    monkeypatch.setattr("project_index.features.migrate.types.MIGRATIONS_DIR", str(root))
    monkeypatch.setattr(
        "project_index.features.migrate.steps.MIGRATIONS_DIR", str(root), raising=False
    )
    return root


@pytest.fixture
def write_steps(migrations_root: Path) -> Callable[..., None]:
    """移し替えの手順のファイル（`{kind}/{バージョン}/steps.yaml`）を書く関数を返す。"""

    def _write(kind: str, version: str, steps: list[YamlObject]) -> None:
        target = migrations_root / kind / version / "steps.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")

    return _write


@pytest.fixture
def versions_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """project-index が参照できる端末の設定と配信元の設定のバージョンを `2` に差し替える。"""
    for name in ("SETTINGS_VERSION", "SOURCE_CONFIG_VERSION"):
        for module in (
            "project_index.features.settings.query",
            "project_index.features.sources.types",
            "project_index.features.sources.service",
            "project_index.features.migrate.service",
            "project_index.features.admin.service",
            "project_index.main",
        ):
            monkeypatch.setattr(f"{module}.{name}", "2", raising=False)


REPO_ROOT = Path(__file__).parents[3]
CLONE_FILES = (
    "src",
    "content",
    "templates",
    "schemas",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "README.md",
)


@dataclass
class DevDocsClone:
    """上流の bare リポジトリと、その project-index のクローン（`.venv` つき）。"""

    root: Path
    work: Path
    bare: Path
    clone: Path
    run_git: Callable[..., str]

    def push_upstream(self, files: dict[str, str], message: str = "upstream") -> str:
        """上流の作業ツリーでファイルを書き換えて commit し、bare へ push して commit の SHA を返す。"""
        for name, content in files.items():
            target = self.work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.run_git(self.work, "add", "-A")
        self.run_git(self.work, "commit", "-m", message)
        self.run_git(self.work, "push", str(self.bare), "develop")
        return self.run_git(self.work, "rev-parse", "HEAD").strip()

    def bump_version(self, version: str) -> dict[str, str]:
        """`pyproject.toml` と `uv.lock` の project-index のバージョンを書き換えた内容を返す。"""
        pyproject = (self.work / "pyproject.toml").read_text(encoding="utf-8")
        lock = (self.work / "uv.lock").read_text(encoding="utf-8")
        old = next(
            line.split('"')[1] for line in pyproject.splitlines() if line.startswith("version = ")
        )
        return {
            "pyproject.toml": pyproject.replace(f'version = "{old}"', f'version = "{version}"', 1),
            "uv.lock": lock.replace(
                f'name = "project-index"\nversion = "{old}"',
                f'name = "project-index"\nversion = "{version}"',
                1,
            ),
        }

    def head(self) -> str:
        """クローンの HEAD の SHA を返す。"""
        return self.run_git(self.clone, "rev-parse", "HEAD").strip()


@pytest.fixture
def project_index_clone(
    tmp_path: Path, run_git: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> DevDocsClone:
    """project-index 自身の小さなコピーを上流にして、`.venv` を作ったクローンを `{tmp}/clone` に作る。"""
    # 依存はキャッシュから入れる（ネットワークを使わない）
    monkeypatch.setenv("UV_OFFLINE", "1")
    work = tmp_path / "work"
    work.mkdir()
    for name in CLONE_FILES:
        source = REPO_ROOT / name
        if source.is_dir():
            shutil.copytree(source, work / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, work / name)
    run_git(work, "init", "-b", "develop")
    run_git(work, "add", "-A")
    run_git(work, "commit", "-m", "init")
    bare = tmp_path / "bare.git"
    run_git(tmp_path, "clone", "--bare", str(work), str(bare))
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", str(bare), str(clone))
    subprocess.run(["uv", "sync"], cwd=clone, check=True, capture_output=True)
    return DevDocsClone(tmp_path, work, bare, clone, run_git)


@pytest.fixture
def start_serve_from_clone() -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """クローンの `.venv` の Python で `project-index serve` を起動する関数を返す（終了時に止める）。"""
    processes: list[subprocess.Popen[str]] = []

    def _start(clone: Path, settings: Path, port: int) -> subprocess.Popen[str]:
        env = {**os.environ, "PROJECT_INDEX_CONFIG": str(settings), "PROJECT_INDEX_PORT": str(port)}
        process = subprocess.Popen(
            [str(clone / ".venv" / "bin" / "python"), "-m", "project_index", "serve"],
            env=env,
            cwd=clone,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        processes.append(process)
        return process

    yield _start
    for process in processes:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)


STARTED_LINE = "Started server process"
RESTART_WAIT_SEC = 90


@pytest.fixture
def call_tool() -> Callable[..., YamlObject]:
    """起動した子プロセスの MCP のツールを JSON-RPC で呼び、結果の辞書を返す関数を返す。"""

    def _call(
        client: httpx.Client, port: int, endpoint: str, name: str, **arguments: object
    ) -> YamlObject:
        response = client.post(
            f"http://127.0.0.1:{port}{endpoint}",
            headers=MCP_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        result: YamlObject = response.json()["result"]
        return result

    return _call


@pytest.fixture
def started_count() -> Callable[[Path], int]:
    """ログに出た「Started server process」の行数を数える関数を返す。"""

    def _count(state_dir: Path) -> int:
        log = state_dir / "logs" / "project-index.log"
        # 1 行の JSON に extra の color_message も同じ文言を持つため、出現数でなく行数を数える
        if not log.exists():
            return 0
        return sum(STARTED_LINE in line for line in log.read_text(encoding="utf-8").splitlines())

    return _count


@pytest.fixture
def wait_for_restart(started_count: Callable[[Path], int]) -> Callable[..., None]:
    """起動の行が増え、読み取り API が応答するまで待つ関数を返す。"""
    import httpx

    def _wait(state_dir: Path, port: int, started: int) -> None:
        deadline = time.monotonic() + RESTART_WAIT_SEC
        while time.monotonic() < deadline:
            if started_count(state_dir) > started:
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/sources", timeout=1).is_success:
                        return
                except httpx.TransportError:
                    pass
            time.sleep(0.3)
        message = "再起動の後に待ち受けを始めなかった"
        raise AssertionError(message)

    return _wait


@pytest.fixture
def time_out_archive(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    """リビジョンの書き出しの `git archive` を、待ち時間の上限を超えたときと同じ失敗にする関数を返す。

    `commits` を渡すとその commit だけ、`times` を渡すと最初のその回数だけ失敗させる。
    返す並びには、失敗させた commit を順に入れる。
    差し替えの時点で動いている project-index のスレッド（前のテストの裏の処理）の `archive` は失敗させず、記録しない。
    """

    def _patch(*, commits: set[str] | None = None, times: int | None = None) -> list[str]:
        failed: list[str] = []
        original = snapshot_module.run_git
        # 差し替えの前から動いている裏の処理のスレッド
        leftover = {
            thread for thread in threading.enumerate() if thread.name.startswith("project-index-")
        }

        def run(
            args: list[str],
            *,
            cwd: Path,
            binary: bool = False,
            timeout: float | None = None,
            limit_key: str = "timeouts.git_sec",
        ) -> str | bytes:
            # 書き出しの対象の commit で、失敗させる回数が残っているときだけ時間切れにする
            if (
                threading.current_thread() not in leftover
                and args[0] == "archive"
                and (commits is None or args[-1] in commits)
                and (times is None or len(failed) < times)
            ):
                failed.append(args[-1])
                raise GitError(
                    list(args),
                    -1,
                    "",
                    timed_out=True,
                    limit_sec=timeout or 0,
                    limit_key=limit_key,
                )
            return original(args, cwd=cwd, binary=binary, timeout=timeout, limit_key=limit_key)

        monkeypatch.setattr(snapshot_module, "run_git", run)
        return failed

    return _patch


# 直コミットの配信元（種類 note は直コミットを許可し、種類 rule は許可しない）
NOTE_SCHEMA = (
    "type: object\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  description: {type: string}\n"
)
DIRECT_RULE_SCHEMA = (
    "type: object\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  related:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        to: {type: string}\n"
    "        type: {type: string}\n"
)
NOTE_LIST_SCRIPT = (
    "import pathlib\n"
    "names = sorted(path.stem for path in pathlib.Path('notes').glob('*.yaml'))\n"
    "out = pathlib.Path('generated')\n"
    "out.mkdir(exist_ok=True)\n"
    "(out / 'notes.txt').write_text('\\n'.join(names) + '\\n')\n"
)
FAILING_SCRIPT = "raise SystemExit(1)\n"


def direct_commit_config(
    *, branch: str = "develop", branches: tuple[str, ...] = (), kinds: tuple[str, ...] = ("note",)
) -> str:
    """種類 note・rule と、文書の一覧を書き出す生成と、直コミットの設定を持つ配信元の設定を作る。"""
    branches_line = f"  branches: [{', '.join(branches)}]\n" if branches else ""
    return (
        "name: sample\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: note\n"
        "    paths: [notes/*.yaml]\n"
        "    schema: schemas/note.schema.yaml\n"
        "    after_write: [list]\n"
        "  - id: rule\n"
        "    paths: [rules/*.yaml]\n"
        "    schema: schemas/rule.schema.yaml\n"
        "generators:\n"
        "  - id: list\n"
        "    run: [python3, scripts/list.py]\n"
        "direct_commit:\n"
        f"  branch: {branch}\n"
        f"{branches_line}"
        f"  kinds: [{', '.join(kinds)}]\n"
    )


# ID の列を持たない要素の種類 rule_entry の文書の行・スキーマと、要素 1 件の管理用の YAML
RULE_ENTRY_ROW = (
    "  - id: rule_entry\n"
    "    paths: [rules.yaml, rules/*.yaml]\n"
    "    schema: schemas/rule-entry.schema.yaml\n"
    "    records: rules\n"
)
RULE_ENTRY_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  rules:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      additionalProperties: false\n"
    "      required: [name]\n"
    "      properties:\n"
    "        name: {type: string}\n"
)
RULE_ENTRIES = "rules:\n  - name: 既存のルール\n"


# 本文の直コミットを断る種類 files（管理用の YAML の行が本文のファイルを指す）と、その文書
FILES_INDEX = "files:\n  - id: f1\n    name: 案内\n    path: f1.md\n"
F1_BODY = "[メモ 1](id:n1)\n"
METADATA_ONLY_FILES = {
    "files/index.yaml": FILES_INDEX,
    "files/f1.md": F1_BODY,
    "notes/n1.yaml": "id: n1\nname: メモ 1\n",
}


def metadata_only_config() -> str:
    """直コミットの設定で種類 files の本文の直コミットを断る、配信元の設定を作る。"""
    return direct_commit_config(kinds=("note", "{id: files, body: false}")).replace(
        "generators:\n",
        "  - id: files\n"
        "    paths: [files/index.yaml]\n"
        "    schema: schemas/note.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
        "generators:\n",
    )


@dataclass
class DirectCommitSource:
    """直コミットの配信元と、リモート・ワークツリー・手元の作業場所。"""

    spec: SourceSpec
    bare: Path
    develop: Path
    x: Path
    local: Path

    @property
    def folder(self) -> Path:
        """配信元のクローン本体。"""
        return self.spec.folder


@pytest.fixture
def make_direct_commit_source(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., DirectCommitSource]:
    """クローン本体（master）・develop と x のワークツリー・ベアリポジトリの origin を持つ直コミットの配信元を作る関数を返す。"""
    # 索引のサーバーが打つコミットの作成者と、端末の git の設定を読まないこと
    for name, value in {
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }.items():
        monkeypatch.setenv(name, value)

    def _make(
        *,
        files: dict[str, str] | None = None,
        config: str | None = None,
        extra_branches: tuple[str, ...] = (),
        direct_commit_kinds: dict[str, list[Path]] | None = None,
        write_api_kinds: list[str] | None = None,
        write_api_config: bool | None = None,
        list_script: str = NOTE_LIST_SCRIPT,
        on_conflict: list[str] | None = None,
    ) -> DirectCommitSource:
        content = {
            "project-index.yaml": config or direct_commit_config(),
            "schemas/note.schema.yaml": NOTE_SCHEMA,
            "schemas/rule.schema.yaml": DIRECT_RULE_SCHEMA,
            "scripts/list.py": list_script,
            "memo.txt": "memo\n",
            "notes/.keep": "",
            "rules/.keep": "",
            **(files or {}),
        }
        local = tmp_path / "local"
        local.mkdir(exist_ok=True)
        spec = make_source("sample", content, branch="master")
        spec.direct_commit_scope = [local]
        spec.direct_commit_kinds = direct_commit_kinds
        spec.direct_commit_write_api_kinds = write_api_kinds
        spec.direct_commit_write_api_config = write_api_config
        spec.direct_commit_on_conflict = on_conflict
        folder = spec.folder
        bare = tmp_path / "remote.git"
        run_git(tmp_path, "init", "--bare", "-b", "master", str(bare))
        run_git(folder, "remote", "add", "origin", str(bare))
        branches = ("develop", *extra_branches)
        for branch in branches:
            run_git(folder, "branch", branch)
        run_git(folder, "push", "origin", "master", *branches)
        worktrees = folder / ".claude" / "worktrees"
        for branch in branches:
            path = worktrees / branch
            run_git(folder, "worktree", "add", str(path), branch)
            run_git(path, "branch", f"--set-upstream-to=origin/{branch}")
        x = worktrees / "x"
        run_git(folder, "worktree", "add", "-b", "feat/x", str(x))
        return DirectCommitSource(
            spec=spec, bare=bare, develop=worktrees / "develop", x=x, local=local
        )

    return _make


@pytest.fixture
def push_from_other_clone(tmp_path: Path, run_git: Callable[..., str]) -> Callable[..., str]:
    """別のクローンからリモートのブランチへ 1 コミットをプッシュし、その SHA を返す関数を返す。"""

    def _push(bare: Path, files: dict[str, str], branch: str = "develop") -> str:
        other = tmp_path / f"other-{branch}"
        if not other.exists():
            run_git(tmp_path, "clone", "-b", branch, str(bare), str(other))
        else:
            run_git(other, "pull", "--ff-only")
        for name, text in files.items():
            (other / name).write_text(text, encoding="utf-8")
        run_git(other, "add", "-A")
        run_git(other, "commit", "-m", "other")
        run_git(other, "push", "origin", branch)
        return run_git(other, "rev-parse", "HEAD").strip()

    return _push


@pytest.fixture
def install_hook() -> Callable[..., None]:
    """ベアリポジトリにフックを置く関数を返す。"""

    def _install(bare: Path, name: str, script: str) -> None:
        hook = bare / "hooks" / name
        hook.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        hook.chmod(0o755)

    return _install


# SQLite の表 `notes` を指す行 `notes_db`（`alias_type: term`）
NOTES_DB_ROW = (
    "  - id: notes_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "{limit}"
    "      columns:\n"
    "        - {{name: id, description: ID}}\n"
    "        - {{name: title, description: タイトル}}\n"
    "        - {{name: summary, description: 要約}}\n"
    "        - {{name: tags, type: json, description: タグ}}\n"
    "        - {{name: aliases, type: json, description: 別名}}\n"
    "    metadata: {{name: title, description: summary}}\n"
    "    alias_type: term\n"
)
NOTES_DB_ROWS = [
    ("n1", "ゲーム実況 1", "今日の目標 1", '["game"]', '["実況"]'),
    ("n2", "雑談 1", "今日の目標 2", '["talk"]', "[]"),
]


def sqlite_files(extra: str = "", *, limit: int | None = None) -> dict[str, str]:
    """YAML の種類 `sample`（文書 2 件）と SQLite の表の行 `notes_db` を持つ配信元のファイル一式を返す（`data/` は Git で追跡しない）。"""
    row = NOTES_DB_ROW.format(limit="" if limit is None else f"      limit: {limit}\n")
    return sample_files(
        **{"project-index.yaml": sample_config(row + extra), ".gitignore": "data/\n"}
    )


def write_notes_db(
    folder: Path,
    rows: list[tuple[str, str, str, str, str]] | None = None,
    *,
    wal: bool = False,
) -> Path:
    """配信元のフォルダの `data/notes.db` に表 `notes` を作って行を入れ、そのパスを返す。"""
    path = folder / "data" / "notes.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE notes (id TEXT, title TEXT, summary TEXT, tags TEXT, aliases TEXT)")
    conn.executemany(
        "INSERT INTO notes VALUES (?, ?, ?, ?, ?)", NOTES_DB_ROWS if rows is None else rows
    )
    conn.commit()
    conn.close()
    return path


def related_notes_files(**overrides: str) -> dict[str, str]:
    """YAML の種類 `sample` と、JSON の列 `related` を持つ SQLite の表の行 `notes_db` の配信元のファイル一式を返す。"""
    row = NOTES_DB_ROW.format(limit="").replace(
        "    metadata: ",
        "        - {name: related, type: json, description: 関連}\n    metadata: ",
    )
    files = {"project-index.yaml": sample_config(row), ".gitignore": "data/\n", **overrides}
    return sample_files(**files)


def write_related_notes_db(folder: Path, *targets: str) -> Path:
    """`data/notes.db` の表 `notes` に列 `related` を加え、`n1` の値で `targets` を指して、そのパスを返す。"""
    path = write_notes_db(folder)
    related = json.dumps([{"to": target, "type": "references"} for target in targets])
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("ALTER TABLE notes ADD COLUMN related TEXT DEFAULT '[]'")
        connection.execute("UPDATE notes SET related = ? WHERE id = 'n1'", (related,))
    return path


def _node_schema(field: str) -> YamlObject:
    """文字列のキー `field` と、自分自身の配列 `children` を持つ定義 `node` を指す宣言を返す。"""
    return {
        "$ref": "#/$defs/node",
        "$defs": {
            "node": {
                "type": "object",
                "properties": {
                    field: {"type": "string"},
                    "children": {"type": "array", "items": {"$ref": "#/$defs/node"}},
                },
            }
        },
    }


# JSON 列の名前 → `columns[]` の要素（`labels` は構造を宣言しない）
JSON_COLUMNS: dict[str, YamlObject] = {
    "stats": {
        "name": "stats",
        "type": "json",
        "description": "統計",
        "json": {
            "schema": {
                "type": "object",
                "properties": {
                    "count": {"type": "integer"},
                    "projects": {"type": "array", "items": {"type": "string"}},
                },
            }
        },
    },
    "actions": {
        "name": "actions",
        "type": "json",
        "description": "操作",
        "json": {
            "schema": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "issue": {"type": "object", "properties": {"number": {"type": "integer"}}}
                    },
                },
            }
        },
    },
    "labels": {"name": "labels", "type": "json", "description": "ラベル"},
    "tree": {
        "name": "tree",
        "type": "json",
        "description": "木",
        "json": {"schema": _node_schema("name")},
    },
    "menu": {
        "name": "menu",
        "type": "json",
        "description": "メニュー",
        "json": {"schema": _node_schema("label")},
    },
}


def json_columns_row(row_id: str, *columns: YamlObject) -> str:
    """`data/notes.db` の表 `notes` の、列 `id` と `columns` を配信する行の YAML を返す。"""
    lines = "".join(
        f"        - {json.dumps(column, ensure_ascii=False)}\n"
        for column in ({"name": "id", "description": "ID"}, *columns)
    )
    return (
        f"  - id: {row_id}\n"
        "    sqlite:\n"
        "      file: data/notes.db\n"
        "      table: notes\n"
        f"      columns:\n{lines}"
    )


def json_notes_files(rows: str) -> dict[str, str]:
    """YAML の種類 `sample` と、JSON 列を持つ SQLite の表の行 `rows` の配信元のファイル一式を返す（`data/` は Git で追跡しない）。"""
    return sample_files(**{"project-index.yaml": sample_config(rows), ".gitignore": "data/\n"})


# (id, stats, actions, labels, tree, menu)
JSON_NOTES_ROWS = [
    (
        "n1",
        '{"count": 9, "projects": ["game"]}',
        '[{"issue": {"number": 12}}]',
        '["draft"]',
        '{"name": "root", "children": [{"name": "leaf"}]}',
        '{"label": "top", "children": [{"label": "sub"}]}',
    ),
    ("n2", '{"count": 10, "projects": ["game", "talk"]}', "[]", '["done"]', None, None),
    ("n3", '{"count": "many"}', None, None, None, None),
]


def write_json_notes_db(folder: Path) -> Path:
    """配信元のフォルダの `data/notes.db` に、JSON の文字列の列を持つ表 `notes` を作って行を入れ、そのパスを返す。"""
    path = folder / "data" / "notes.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE notes"
            " (id TEXT, title TEXT, stats TEXT, actions TEXT, labels TEXT, tree TEXT, menu TEXT)"
        )
        connection.executemany(
            "INSERT INTO notes (id, stats, actions, labels, tree, menu) VALUES (?, ?, ?, ?, ?, ?)",
            JSON_NOTES_ROWS,
        )
    return path
