from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import httpx
import pytest

from project_index.features.settings.types import TerminalConfig
from project_index.shared.narrowing import as_yaml_object
from project_index.shared.version import RUNNING_VERSION
from tests.conftest import dig
from tests.integration.server.conftest import SHORT_TIMEOUTS, wait_for

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from project_index.shared.json_types import YamlObject
    from tests.integration.server.conftest import DevDocsClone, SourceSpec

SETTINGS_QUERY = "src/project_index/features/settings/query.py"
MIGRATION_STEPS = (
    "steps:\n  - op: add\n    path: port\n    value: 8786\n    description: ポートを足す\n"
)
SLOW_CONFIG = (
    "name: slow\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "    converter: sleepy\n"
    "converters:\n"
    "  - id: sleepy\n"
    "    run: [python3, scripts/sleepy.py]\n"
)
SLEEPY = """import sys
import time
from pathlib import Path
Path(__file__).with_name("entered").touch()
sys.stdin.read()
time.sleep(3)
print('# 眠ってから返した')
"""
UPDATE_CALL = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "update", "arguments": {}},
    }
)
NO_RESTART_WAIT_SEC = 3
# 上流に積む新しいバージョン（稼働中のバージョンの次のメジャー）
NEXT_VERSION = f"{int(RUNNING_VERSION.split('.')[0]) + 1}.0.0"
# 端末の設定に `mdmark_ref` を記載しない場合の参照
DEFAULT_MDMARK_REF = cast("str", TerminalConfig.model_fields["mdmark_ref"].default)
NPM_DEFAULT = (
    f"install -g https://codeload.github.com/shuhei1101/mdmark/tar.gz/{DEFAULT_MDMARK_REF}"
)
NPM_V0_13_0 = "install -g https://codeload.github.com/shuhei1101/mdmark/tar.gz/v0.13.0"
NPM_PREFIX = "prefix -g"
OLD_MDMARK = "echo v0.15.0\n"
NEW_MDMARK = "echo v0.16.0\n"
# `--version` を持たない v0.13.0 以前の CLI
MDMARK_WITHOUT_VERSION = "echo 'Unknown option' >&2\nexit 1\n"
REINSTALLED_DEFAULT = {"ref": DEFAULT_MDMARK_REF, "reinstalled": True}


@dataclass(frozen=True)
class FakeTools:
    """`PATH` の先頭に配置した `npm`・`mdmark` の偽物と、`npm` が受けた引数の記録。

    `installed` は npm グローバル配置先の `mdmark`、`shadow` はそれより先に見つかる `mdmark`。
    """

    log: Path
    installed: Path
    shadow: Path

    def npm_calls(self) -> list[str]:
        """`npm` が受けた引数を、呼ばれた順に 1 回 1 行で返す。"""
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()


def _write_script(path: Path, body: str) -> None:
    """実行できるシェルスクリプトを書く。"""
    path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _without_mdmark(folder: Path, shadow: Path) -> str:
    """`PATH` のフォルダを、`mdmark` を持つときだけ `mdmark` 以外の項目へのリンクを持つ一時フォルダにして返す。"""
    # mdmark を持たないフォルダは、そのまま使う
    if not (folder / "mdmark").exists():
        return str(folder)
    # mdmark を持つフォルダは、同じフォルダの uv などを残すために mdmark 以外をリンクで写す
    shadow.mkdir()
    for item in folder.iterdir():
        if item.name != "mdmark":
            (shadow / item.name).symlink_to(item)
    return str(shadow)


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., FakeTools]:
    """`npm`（と任意で `mdmark`）の偽物を `PATH` の先頭に置く関数を返す。

    元の `PATH` の `mdmark` を持つフォルダは、`mdmark` 以外の項目へのリンクを持つ一時フォルダに
    差し替えるので、端末の mdmark の CLI は見えず、同じフォルダの `uv` などは見える。
    """

    def _install(
        *,
        mdmark: bool = True,
        npm_exit: int = 0,
        npm_stderr: str = "",
        new_mdmark: str = NEW_MDMARK,
        shadow_mdmark: str | None = None,
    ) -> FakeTools:
        bin_dir = tmp_path / "fake-bin"
        shadow_dir = tmp_path / "shadow-bin"
        prefix = tmp_path / "npm-prefix"
        for folder in (bin_dir, shadow_dir, prefix / "bin"):
            folder.mkdir(parents=True)
        tools = FakeTools(
            log=tmp_path / "npm-calls.log",
            installed=prefix / "bin" / "mdmark",
            shadow=shadow_dir / "mdmark",
        )
        # 偽物の npm: `prefix -g` は配置先を返却し、`install -g` は成功するときだけ mdmark を入れ替える
        released = tmp_path / "released-mdmark"
        _write_script(released, new_mdmark)
        stderr = f"echo '{npm_stderr}' >&2\n" if npm_stderr else ""
        replace = f"cp {released} {tools.installed}\n" if npm_exit == 0 else ""
        _write_script(
            bin_dir / "npm",
            f'echo "$*" >> {tools.log}\n'
            f'if [ "$1" = prefix ]; then echo {prefix}; exit 0; fi\n'
            f"{stderr}{replace}exit {npm_exit}\n",
        )
        if mdmark:
            _write_script(tools.installed, OLD_MDMARK)
        if shadow_mdmark is not None:
            _write_script(tools.shadow, shadow_mdmark)
        rest = [
            _without_mdmark(Path(folder), tmp_path / f"path-{index}")
            for index, folder in enumerate(os.environ.get("PATH", "").split(os.pathsep))
            if folder
        ]
        front = [str(bin_dir), str(shadow_dir), str(prefix / "bin")]
        monkeypatch.setenv("PATH", os.pathsep.join([*front, *rest]))
        return tools

    return _install


def _slow_update(port: int) -> tuple[socket.socket, bytes]:
    """`update` の要求の本文を途中まで送った接続と、残りの本文を返す。"""
    body = UPDATE_CALL.encode("utf-8")
    head = (
        "POST /_admin/mcp/ HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Accept: application/json, text/event-stream\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    sock.sendall(head + body[:10])
    return sock, body[10:]


def _read_result(sock: socket.socket) -> YamlObject:
    """接続が閉じるまで応答を読み、JSON-RPC の結果の辞書を返す。"""
    chunks: list[bytes] = []
    while chunk := sock.recv(65536):
        chunks.append(chunk)
    payload = b"".join(chunks).split(b"\r\n\r\n", 1)[1]
    result: YamlObject = json.loads(payload)["result"]
    return result


def test_normal(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """新しい commit を取り込み、依存を入れ直して起動し直す（正常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    started_head = project_index_clone.head()
    upstream = project_index_clone.push_upstream(
        project_index_clone.bump_version(NEXT_VERSION), "bump"
    )
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    with httpx.Client(timeout=30) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
    # 検証
    assert result["structuredContent"] == {
        "previous_version": RUNNING_VERSION,
        "version": NEXT_VERSION,
        "updated": True,
        "migration_needed": False,
        "restarting": True,
        "previous_commit": started_head,
        "commit": upstream,
        "mdmark": REINSTALLED_DEFAULT,
    }
    assert project_index_clone.head() == upstream
    assert dig(status, "structuredContent", "version") == NEXT_VERSION
    assert tools.npm_calls() == [NPM_DEFAULT, NPM_PREFIX]
    assert NEW_MDMARK in tools.installed.read_text(encoding="utf-8")


def test_normal_when_up_to_date(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """上流に新しい commit が無いと、クローンを変えずに mdmark の CLI だけを入れ直して返す（正常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    started = started_count(state_dir)
    head = project_index_clone.head()
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    time.sleep(NO_RESTART_WAIT_SEC)
    # 検証
    data = as_yaml_object(result["structuredContent"])
    assert dig(data, "updated") is False
    assert dig(data, "restarting") is False
    assert dig(data, "version") == dig(data, "previous_version")
    assert dig(data, "commit") == head
    assert dig(data, "previous_commit") == head
    assert dig(data, "mdmark") == REINSTALLED_DEFAULT
    assert tools.npm_calls() == [NPM_DEFAULT, NPM_PREFIX]
    assert project_index_clone.head() == head
    assert started_count(state_dir) == started
    assert process.poll() is None


def test_normal_when_running_process_stale(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """取り込む commit が無くても、クローンの HEAD が起動した commit と違えば、依存を入れ直して起動し直す（正常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    started_head = project_index_clone.head()
    upstream = project_index_clone.push_upstream(
        project_index_clone.bump_version(NEXT_VERSION), "bump"
    )
    project_index_clone.run_git(project_index_clone.clone, "pull", "--ff-only")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    with httpx.Client(timeout=30) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
    # 検証
    assert result["structuredContent"] == {
        "previous_version": RUNNING_VERSION,
        "version": NEXT_VERSION,
        "updated": False,
        "migration_needed": False,
        "restarting": True,
        "previous_commit": started_head,
        "commit": upstream,
        "mdmark": REINSTALLED_DEFAULT,
    }
    assert started_head != upstream
    assert dig(status, "structuredContent", "commit") == upstream
    assert dig(status, "structuredContent", "version") == NEXT_VERSION
    assert tools.npm_calls() == [NPM_DEFAULT, NPM_PREFIX]


def test_normal_when_migration_needed(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """新しいバージョンに移し替えの手順があると、再起動せずに返す（正常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    query = (project_index_clone.work / SETTINGS_QUERY).read_text(encoding="utf-8")
    project_index_clone.push_upstream(
        {
            **project_index_clone.bump_version(NEXT_VERSION),
            SETTINGS_QUERY: query.replace('SETTINGS_VERSION = "2"', 'SETTINGS_VERSION = "3"'),
            "src/project_index/migrations/settings/3/steps.yaml": MIGRATION_STEPS,
        },
        "migration",
    )
    started = started_count(state_dir)
    before = settings.read_text(encoding="utf-8")
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    time.sleep(NO_RESTART_WAIT_SEC)
    with httpx.Client(timeout=30) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
    # 検証
    data = as_yaml_object(result["structuredContent"])
    assert dig(data, "updated") is True
    assert dig(data, "migration_needed") is True
    assert dig(data, "restarting") is False
    assert dig(data, "mdmark") == REINSTALLED_DEFAULT
    assert tools.npm_calls() == [NPM_DEFAULT, NPM_PREFIX]
    assert settings.read_text(encoding="utf-8") == before
    assert dig(status, "structuredContent", "version") == RUNNING_VERSION
    assert started_count(state_dir) == started


def test_error_when_pull_fails(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """fast-forward できないと、クローンに触らず再起動もしない（異常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.run_git(project_index_clone.clone, "commit", "--allow-empty", "-m", "local")
    head = project_index_clone.head()
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "upstream")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    time.sleep(NO_RESTART_WAIT_SEC)
    # 検証
    text = str(dig(result, "content", 0, "text"))
    assert result["isError"] is True
    assert text.startswith("UpdateFailedError")
    assert "git pull --ff-only" in text
    assert "fast-forward" in text
    assert tools.npm_calls() == []
    assert project_index_clone.head() == head
    assert started_count(state_dir) == started
    assert process.poll() is None


def test_error_when_restart_in_progress(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """`restart` の停止を待っている間に `update` を呼ぶと、クローンに触らず断る（異常系）。"""
    # 準備
    files = sample_file_set(**{"project-index.yaml": SLOW_CONFIG, "scripts/sleepy.py": SLEEPY})
    slow = make_source("slow", files, git=False)
    settings = write_settings(slow, extra=SHORT_TIMEOUTS)
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    head = project_index_clone.head()
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "upstream")
    started = started_count(state_dir)

    def convert() -> None:
        with httpx.Client(timeout=30) as client:
            call_tool(
                client,
                port,
                "/_admin/mcp/",
                "try_convert",
                path=str(slow.folder),
                file="docs/doc-1.yaml",
            )

    converting = threading.Thread(target=convert)
    # 実行（眠る変換の途中で、update の要求を送りかけたまま restart を呼び、残りを送る）
    converting.start()
    wait_for((slow.folder / "scripts" / "entered").exists, "変換のスクリプトが始まらなかった")
    sock, rest = _slow_update(port)
    with httpx.Client(timeout=30) as client:
        call_tool(client, port, "/_admin/mcp/", "restart")
    sock.sendall(rest)
    result = _read_result(sock)
    sock.close()
    converting.join(timeout=60)
    wait_for_restart(state_dir, port, started)
    # 検証
    assert result["isError"] is True
    assert str(dig(result, "content", 0, "text")).startswith("RestartInProgressError")
    assert project_index_clone.head() == head


def test_normal_when_mdmark_absent(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """`PATH` に mdmark の CLI が無いと、入れ直さずに更新する（正常系）。"""
    # 準備
    tools = fake_tools(mdmark=False)
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "bump")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    # 検証
    data = as_yaml_object(result["structuredContent"])
    assert dig(data, "updated") is True
    assert dig(data, "restarting") is True
    assert "mdmark" not in data
    assert tools.npm_calls() == []


def test_normal_when_mdmark_reinstall_fails(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """`npm` が失敗しても、理由を応答に入れて更新と再起動を続ける（正常系）。"""
    # 準備
    tools = fake_tools(npm_exit=1, npm_stderr="npm error code ENOTFOUND")
    settings = write_settings(make_source("sample"), extra="mdmark_ref: v0.13.0")
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "bump")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    with httpx.Client(timeout=30) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
    # 検証
    data = as_yaml_object(result["structuredContent"])
    assert result.get("isError") is not True
    assert dig(data, "updated") is True
    assert dig(data, "restarting") is True
    assert dig(data, "mdmark", "ref") == "v0.13.0"
    assert dig(data, "mdmark", "reinstalled") is False
    assert f"npm {NPM_V0_13_0}" in str(dig(data, "mdmark", "error"))
    assert "npm error code ENOTFOUND" in str(dig(data, "mdmark", "error"))
    assert tools.npm_calls() == [NPM_V0_13_0]
    assert dig(status, "structuredContent", "version") == NEXT_VERSION


def test_normal_when_mdmark_shadowed(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """`npm` が成功しても、`PATH` で使用される CLI のバージョンが違えば、理由を応答に入れて更新と再起動を続ける（正常系）。"""
    # 準備
    tools = fake_tools(shadow_mdmark=OLD_MDMARK)
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "bump")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    with httpx.Client(timeout=30) as client:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
    # 検証
    data = as_yaml_object(result["structuredContent"])
    error = str(dig(data, "mdmark", "error"))
    assert result.get("isError") is not True
    assert dig(data, "updated") is True
    assert dig(data, "restarting") is True
    assert dig(data, "mdmark", "ref") == DEFAULT_MDMARK_REF
    assert dig(data, "mdmark", "reinstalled") is False
    assert f"{tools.shadow}・v0.15.0" in error
    assert f"{tools.installed}・v0.16.0" in error
    assert OLD_MDMARK in tools.shadow.read_text(encoding="utf-8")
    assert dig(status, "structuredContent", "version") == NEXT_VERSION


def test_normal_when_mdmark_version_unsupported(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """`--version` を持たないバージョンへ入れ直しても、npm グローバル配置先と `PATH` の CLI が同じファイルなら成功にする（正常系）。"""
    # 準備
    tools = fake_tools(new_mdmark=MDMARK_WITHOUT_VERSION)
    settings = write_settings(make_source("sample"), extra="mdmark_ref: v0.13.0")
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "bump")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    # 検証
    data = as_yaml_object(result["structuredContent"])
    assert dig(data, "updated") is True
    assert dig(data, "restarting") is True
    assert dig(data, "mdmark") == {"ref": "v0.13.0", "reinstalled": True}
    assert tools.npm_calls() == [NPM_V0_13_0, NPM_PREFIX]
    assert MDMARK_WITHOUT_VERSION in tools.installed.read_text(encoding="utf-8")


def test_normal_when_mdmark_version_unavailable(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """`PATH` で使用される CLI が違うファイルで、`--version` が失敗すれば、理由を応答に入れて更新と再起動を続ける（正常系）。"""
    # 準備
    tools = fake_tools(shadow_mdmark=MDMARK_WITHOUT_VERSION)
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "bump")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    wait_for_restart(state_dir, port, started)
    # 検証
    data = as_yaml_object(result["structuredContent"])
    error = str(dig(data, "mdmark", "error"))
    assert result.get("isError") is not True
    assert dig(data, "updated") is True
    assert dig(data, "restarting") is True
    assert dig(data, "mdmark", "reinstalled") is False
    assert f"{tools.shadow}・取得できません" in error
    assert str(tools.installed) in error


def test_error_when_terminal_config_invalid(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    project_index_clone: DevDocsClone,
    start_serve_from_clone: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    fake_tools: Callable[..., FakeTools],
) -> None:
    """端末の設定がスキーマに違反すると、クローンに触らずに違反を返す（異常系）。"""
    # 準備
    tools = fake_tools()
    settings = write_settings(make_source("sample"))
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve_from_clone(project_index_clone.clone, settings, port)
    wait_until_serving(process, port)
    head = project_index_clone.head()
    project_index_clone.push_upstream(project_index_clone.bump_version(NEXT_VERSION), "upstream")
    settings.write_text(settings.read_text(encoding="utf-8") + "mdmark_ref: -x\n", encoding="utf-8")
    started = started_count(state_dir)
    # 実行
    with httpx.Client(timeout=300) as client:
        result = call_tool(client, port, "/_admin/mcp/", "update")
    time.sleep(NO_RESTART_WAIT_SEC)
    # 検証
    text = str(dig(result, "content", 0, "text"))
    assert result["isError"] is True
    assert text.startswith("TerminalConfigInvalidError")
    assert "mdmark_ref" in text
    assert project_index_clone.head() == head
    assert tools.npm_calls() == []
    assert started_count(state_dir) == started
    assert process.poll() is None
