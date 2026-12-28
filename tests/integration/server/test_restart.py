from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
from typing import TYPE_CHECKING

import httpx

from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from project_index.shared.runtime import DOCS_WORKERS
from tests.conftest import dig
from tests.integration.server.conftest import (
    SHORT_TIMEOUTS,
    started_judges,
    wait_for,
    wait_judges_reaped,
)

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable
    from pathlib import Path

    from project_index.shared.json_types import YamlObject
    from tests.integration.server.conftest import SourceSpec

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "integration-test", "version": "0"},
    },
}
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
# 起動し直した後に配信元の読み込みが終わるのを待つ上限と、status を呼び直す間隔
LOADING_WAIT_SEC = 60
LOADING_POLL_SEC = 0.3
SLEEPY = """import sys
import time
from pathlib import Path
Path(__file__).with_name("entered").touch()
sys.stdin.read()
time.sleep(3)
print('# 眠ってから返した')
"""


def _status_after_loading(
    call_tool: Callable[..., YamlObject], client: httpx.Client, port: int
) -> YamlObject:
    """`status` を `loading` が `false` になるまで呼び直し、その結果を返す。"""
    deadline = time.monotonic() + LOADING_WAIT_SEC
    while True:
        status = call_tool(client, port, "/_admin/mcp/", "status", format="json")
        if (
            not as_yaml_object(dig(status, "structuredContent")).get("loading")
            or time.monotonic() > deadline
        ):
            return status
        time.sleep(LOADING_POLL_SEC)


def test_normal(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
) -> None:
    """応答を返した後に起動し直し、同じプロセス ID で待ち受ける（正常系）。"""
    # 準備
    sample = make_source("sample")
    settings = write_settings(sample)
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    started = started_count(state_dir)
    judges = started_judges(process.pid)
    # 実行（/mcp の接続を張ったまま restart を呼ぶ）
    with httpx.Client(timeout=15) as client:
        client.post(f"http://127.0.0.1:{port}/mcp/", headers=MCP_HEADERS, json=INITIALIZE)
        restarted = call_tool(client, port, "/_admin/mcp/", "restart")
    wait_for_restart(state_dir, port, started)
    with httpx.Client(timeout=15) as client:
        status = _status_after_loading(call_tool, client, port)
        reopened = client.post(
            f"http://127.0.0.1:{port}/mcp/", headers=MCP_HEADERS, json=INITIALIZE
        )
    # 検証
    sources = {
        str(dig(item, "id")): as_yaml_object(item)
        for item in as_yaml_list(dig(status, "structuredContent", "sources"))
    }
    assert process.poll() is None
    assert restarted["structuredContent"] == {"pid": process.pid, "restarting": True}
    assert dig(status, "structuredContent", "pid") == process.pid
    assert dig(status, "structuredContent", "loading") is False
    assert sources["sample"]["status"] == "serving"
    assert started_count(state_dir) == started + 1
    assert reopened.status_code == 200
    # 再起動の前の判定の子プロセスが残っていない（親の ID が変わらないため、回収まで確認する）
    wait_judges_reaped(judges)


def test_error_when_restart_in_progress(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    sample_file_set: Callable[..., dict[str, str]],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
) -> None:
    """停止を待っている間に 2 回目の restart を呼ぶと断る（異常系）。"""
    # 準備
    files = sample_file_set(
        **{"project-index.yaml": SLOW_CONFIG, "scripts/sleepy.py": SLEEPY},
    )
    slow = make_source("slow", files, git=False)
    settings = write_settings(slow, extra=SHORT_TIMEOUTS)
    state_dir = settings.parent / "state"
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    started = started_count(state_dir)
    results: dict[str, YamlObject] = {}

    def convert() -> None:
        with httpx.Client(timeout=30) as client:
            results["convert"] = call_tool(
                client,
                port,
                "/_admin/mcp/",
                "try_convert",
                path=str(slow.folder),
                file="docs/doc-1.yaml",
            )

    def restart(label: str) -> None:
        with httpx.Client(timeout=30) as client:
            results[label] = call_tool(client, port, "/_admin/mcp/", "restart")

    # 実行（眠る変換の途中で、restart を 2 つ同時に呼ぶ）
    threads = [threading.Thread(target=convert)]
    threads[0].start()
    wait_for((slow.folder / "scripts" / "entered").exists, "変換のスクリプトが始まらなかった")
    threads += [threading.Thread(target=restart, args=(label,)) for label in ("first", "second")]
    for thread in threads[1:]:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    wait_for_restart(state_dir, port, started)
    # 検証
    outcomes = sorted(
        (bool(results[label].get("isError")), str(dig(results[label], "content", 0, "text")))
        for label in ("first", "second")
    )
    assert outcomes[0][0] is False
    assert outcomes[1][0] is True
    assert outcomes[1][1].startswith("RestartInProgressError")
    assert started_count(state_dir) == started + 1
    assert process.poll() is None


# 作業場所が止める worktree のフォルダの配下のときだけ、解除のファイルができるまで待ってから本物の git を呼ぶ包み
BLOCKING_GIT = """#!/bin/sh
case "$(pwd -P)/" in
  "{block}"/*) pwd -P >> "{entered}"; while [ ! -f "{release}" ]; do sleep 0.1; done ;;
esac
exec "{git}" "$@"
"""
# status が応答する上限（SC-16 の期待値）
STATUS_LIMIT_SEC = 5
# restart が応答する上限（非機能要件『文書の MCP の応答の上限』）
RESTART_LIMIT_SEC = 90
# restart の応答から待ち受け直すまでの上限（IF-10 の期待値）:
# 停止の待ちの上限（17 秒 × 1.2 の切り上げ = 21 秒）+ 非機能要件『起動から接続を受け付けるまでの時間』（20 秒）
RELISTEN_LIMIT_SEC = 21 + 20


def test_normal_when_docs_mcp_clogged(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
    add_worktree: Callable[..., Path],
    call_tool: Callable[..., YamlObject],
    started_count: Callable[[Path], int],
    wait_for_restart: Callable[..., None],
    tmp_path: Path,
) -> None:
    """文書の MCP の実行スロットが埋まっていても応答し、起動し直す（正常系）。"""
    # 準備
    sample = make_source("sample")
    worktrees = [add_worktree(sample.folder, f"w{n:02d}") for n in range(DOCS_WORKERS + 2)]
    release = tmp_path / "release"
    entered = tmp_path / "entered"
    entered.touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "git"
    wrapper.write_text(
        BLOCKING_GIT.format(
            block=(sample.folder / ".claude" / "worktrees").resolve(),
            release=release,
            entered=entered,
            git=shutil.which("git"),
        ),
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    settings = write_settings(
        sample,
        extra=SHORT_TIMEOUTS,
    )
    state_dir = settings.parent / "state"
    port = free_port()
    path = f"{bin_dir}:{os.environ['PATH']}"
    process = start_serve(settings, port, extra_env={"PATH": path})
    wait_until_serving(process, port)
    started = started_count(state_dir)

    def search(worktree: Path) -> None:
        # 詰まった状態を作るだけで結果は見ない（時間切れと、再起動で切られた空の応答は捨てる）
        with (
            httpx.Client(timeout=5) as client,
            contextlib.suppress(httpx.HTTPError, ValueError, KeyError),
        ):
            call_tool(client, port, "/mcp/", "search_docs", cwd=str(worktree), view="count")

    clogging = [threading.Thread(target=search, args=(w,)) for w in worktrees]
    [thread.start() for thread in clogging]
    wait_for(
        lambda: len(set(entered.read_text(encoding="utf-8").splitlines())) >= DOCS_WORKERS,
        "文書の MCP の実行スロットが埋まらなかった",
    )
    # 実行
    with httpx.Client(timeout=RESTART_LIMIT_SEC + 5) as client:
        status_started = time.monotonic()
        call_tool(client, port, "/_admin/mcp/", "status", format="json")
        status_sec = time.monotonic() - status_started
        restart_started = time.monotonic()
        restarted = call_tool(client, port, "/_admin/mcp/", "restart")
        restart_sec = time.monotonic() - restart_started
    responded_at = time.monotonic()
    wait_for_restart(state_dir, port, started)
    relisten_sec = time.monotonic() - responded_at
    with httpx.Client(timeout=15) as client:
        status = _status_after_loading(call_tool, client, port)
    release.write_text("", encoding="utf-8")
    [thread.join(timeout=30) for thread in clogging]
    # 検証
    sources = {
        str(dig(item, "id")): as_yaml_object(item)
        for item in as_yaml_list(dig(status, "structuredContent", "sources"))
    }
    assert status_sec < STATUS_LIMIT_SEC
    assert restart_sec < RESTART_LIMIT_SEC
    assert relisten_sec < RELISTEN_LIMIT_SEC
    assert restarted["structuredContent"] == {"pid": process.pid, "restarting": True}
    assert sources["sample"]["status"] == "serving"
    assert process.poll() is None
