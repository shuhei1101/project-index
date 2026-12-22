from __future__ import annotations

import dataclasses
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import TYPE_CHECKING, cast

import httpx
import pytest

from project_index import main as main_module
from project_index.features.post_write.judge_pool import JUDGE_PROCESSES, JudgePool
from project_index.features.seen.types import SessionKey
from project_index.server.app import build_app
from project_index.shared.runtime import DOCS_WORKERS
from tests.conftest import objects
from tests.integration.server.conftest import (
    ALIAS_ROWS,
    FILES_ROW,
    TERM_SCHEMA,
    sample_config,
    sample_sync_files,
    started_judges,
    wait_for,
    wait_judges_reaped,
)

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable, Generator
    from pathlib import Path

    import httpx2
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from project_index.shared.json_types import YamlObject
    from tests.integration.server.conftest import LoadingServerEnv, ServerEnv, SourceSpec

ENDPOINT = "/_admin/post-write"
# 通知が案内する、基準の文書を取得する search_docs の引数
ADD_ROW_CRITERIA = (
    'filter: {"field": "id", "op": "eq", "values": ["flowchart-metadata-draft",'
    ' "flowchart-metadata-related", "flowchart-metadata-alias"]}'
)
UPDATE_ROW_CRITERIA = (
    'filter: {"field": "id", "op": "eq", "values": ["review-metadata-changed",'
    ' "flowchart-metadata-related", "flowchart-metadata-alias"]}'
)
# 止めた処理の合図と応答を待つ上限
WAIT_SEC = 30
# 本物の判定の前に処理を差し込む判定の子プロセスの前半（`before` を後半で定義する）
JUDGE_HEAD = """
import os, pathlib, sys, time
from project_index.features.post_write import judge_worker
folder = pathlib.Path(sys.argv[1])
judge = judge_worker.classify_path
def classify(task):
    before(task)
    return judge(task)
judge_worker.classify_path = classify
"""
JUDGE_TAIL = "judge_worker.serve_tasks(sys.stdin.buffer, sys.stdout.buffer)\n"
# 判定を始めたパスを記録し、合図のファイルができるまで止める
HELD = """
def before(task):
    with (folder / "entered").open("a") as entered:
        entered.write(task.path + "\\n")
    while not (folder / "gate").exists():
        time.sleep(0.01)
"""
# 1 回目の判定のみ、途中でプロセスを終了する
EXITS_ONCE = """
def before(task):
    if not (folder / "failed").exists():
        (folder / "failed").touch()
        os._exit(3)
"""
# 1 回目の判定のみ、例外を出す
RAISES_ONCE = """
def before(task):
    if not (folder / "failed").exists():
        (folder / "failed").touch()
        raise RuntimeError("判定できない")
"""


def _post(env: ServerEnv, body: dict[str, object]) -> httpx2.Response:
    """`POST /_admin/post-write` をフックと同じく Origin なしで呼ぶ。"""
    client: TestClient = env.client
    return client.post(ENDPOINT, json=body)


def _judges(folder: Path, before: str) -> JudgePool:
    """本物の判定の前に `before` を動かす、判定の子プロセスの一式を作る。"""
    folder.mkdir(exist_ok=True)
    script = JUDGE_HEAD + before + JUDGE_TAIL
    return JudgePool(command=(sys.executable, "-c", script, str(folder)))


def _entered(folder: Path) -> list[str]:
    """判定を始めたパスを、始めた順に返す。"""
    path = folder / "entered"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _wait_entered(folder: Path, count: int) -> None:
    """`count` 件の判定が始まるまで待つ。"""
    wait_for(lambda: len(_entered(folder)) == count, "判定が始まらなかった")


def _record_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """通知の判定の要求を処理した記録の行の本文を返す。"""
    messages = [record.getMessage() for record in caplog.records]
    return [text for text in messages if "要求を処理した（tool=post_write" in text]


def _send(port: int, body: dict[str, object]) -> socket.socket:
    """本文を送信し、応答を待たずに、開いたままの接続を返す。"""
    data = json.dumps(body).encode()
    head = (
        f"POST {ENDPOINT} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n"
    )
    connection = socket.create_connection(("127.0.0.1", port), timeout=WAIT_SEC)
    connection.sendall(head.encode() + data)
    return connection


def _post_to(port: int, body: dict[str, object]) -> list[YamlObject]:
    """待ち受けるサーバーに送信し、応答の `notices` を返す。"""
    response = httpx.post(f"http://127.0.0.1:{port}{ENDPOINT}", json=body, timeout=WAIT_SEC)
    assert response.status_code == 200
    return objects(cast("YamlObject", response.json())["notices"])


def _kill(pids: list[int]) -> None:
    """プロセスを `SIGKILL` で終了する。"""
    for pid in pids:
        os.kill(pid, signal.SIGKILL)


@contextmanager
def _paused(process: subprocess.Popen[str]) -> Generator[None]:
    """範囲の間、プロセスを一時停止する。"""
    process.send_signal(signal.SIGSTOP)
    try:
        yield
    finally:
        process.send_signal(signal.SIGCONT)


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """行があるファイルを初めて渡すと update_row の通知を返し、2 回目は返さない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    # 実行
    first = _post(env, {"session_id": "s1", "paths": [path]})
    second = _post(env, {"session_id": "s1", "paths": [path]})
    other = _post(env, {"session_id": "s2", "paths": [path]})
    # 検証
    assert first.status_code == 200
    assert first.json()["notices"] == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]
    assert "中身と合わなくなったときだけ" in first.json()["additional_context"]
    assert UPDATE_ROW_CRITERIA in first.json()["additional_context"]
    assert "flowchart-metadata-draft" not in first.json()["additional_context"]
    assert second.json() == {"notices": [], "additional_context": ""}
    assert len(other.json()["notices"]) == 1
    # 2 回目の要求では、判定が動かない（待ちと処理の時間が加算されない）
    records = _record_lines(caplog)
    assert len(records) == 3
    assert "slot_wait=0.000 lock_wait=0.000 elapsed=0.000" not in records[0]
    assert "slot_wait=0.000 lock_wait=0.000 elapsed=0.000" in records[1]


def test_normal_when_no_row(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """管理用の YAML の範囲にあり行の無いファイルは add_row の通知を返す（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/extra0.py")
    # 実行
    response = _post(env, {"session_id": "s1", "paths": [path]})
    # 検証
    body = response.json()
    assert [notice["action"] for notice in body["notices"]] == ["add_row"]
    assert "行を追加します" in body["additional_context"]
    assert ADD_ROW_CRITERIA in body["additional_context"]
    assert "review-metadata-changed" not in body["additional_context"]


def test_normal_when_actions_mixed(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """1 回の要求に行の無いファイルと行のあるファイルがあると、それぞれの基準を案内する（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    paths = [str(sample.folder / "src/a.py"), str(sample.folder / "src/extra0.py")]
    # 実行
    response = _post(env, {"session_id": "s1", "paths": paths})
    # 検証
    body = cast("YamlObject", response.json())
    lines = str(body["additional_context"]).splitlines()
    assert [(notice["path"], notice["action"]) for notice in objects(body["notices"])] == [
        (paths[0], "update_row"),
        (paths[1], "add_row"),
    ]
    assert len([line for line in lines if ADD_ROW_CRITERIA in line]) == 1
    assert len([line for line in lines if UPDATE_ROW_CRITERIA in line]) == 1


def test_normal_when_source_has_aliases_and_rule_index(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """alias_type の行と rules.yaml を持つ配信元では、文面にそれぞれ 1 行を足す（正常系）。"""
    # 準備
    files = sample_sync_files(unindexed=1)
    files["project-index.yaml"] = sample_config(FILES_ROW + ALIAS_ROWS, version="3")
    files["schemas/term.schema.yaml"] = TERM_SCHEMA
    files["terms/scope.yaml"] = "id: scope\nname: 作業範囲\ndescription: 触ってよい範囲\n"
    files["rules.yaml"] = "rules: []\n"
    sample = make_source("sample", files)
    env = make_server(sample)
    # 実行
    response = _post(env, {"session_id": "s1", "paths": [str(sample.folder / "src/a.py")]})
    # 検証
    text = response.json()["additional_context"]
    assert "alias_type の行の文書に追加します" in text
    assert "rules.yaml のエントリを修正します" in text


def test_normal_when_path_not_notified(
    tmp_path: Path, make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """通知の対象に該当しないパスは通知せず、通知済みの記録にも追加しない（正常系）。"""
    # 準備
    files = sample_sync_files(unindexed=1)
    files["tmp/x.md"] = "# x\n"
    sample = make_source("sample", files)
    env = make_server(sample)
    outside = tmp_path / "outside.md"
    outside.write_text("# outside\n", encoding="utf-8")
    skipped = [
        str(sample.folder / "src/files.yaml"),
        str(sample.folder / "project-index.yaml"),
        str(sample.folder / "tmp/x.md"),
        str(sample.folder / "docs/doc-1.yaml"),
        str(outside),
    ]
    # 実行
    first = _post(env, {"session_id": "s1", "paths": skipped})
    second = _post(env, {"session_id": "s1", "paths": [str(sample.folder / "src/a.py")]})
    # 検証
    assert first.json() == {"notices": [], "additional_context": ""}
    assert [notice["path"] for notice in second.json()["notices"]] == [
        str(sample.folder / "src/a.py")
    ]


def test_normal_when_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """配信元の読み込みを待たずに、通知せずに答える（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    loading = make_loading_server(sample)
    path = str(sample.folder / "src/a.py")
    # 実行
    response = _post(loading.env, {"session_id": "s1", "paths": [path]})
    # 検証
    assert response.status_code == 200
    assert response.json() == {"notices": [], "additional_context": ""}
    assert loading.env.handlers.registry.loading is True
    assert loading.env.handlers.notified.take_new(SessionKey("s1", ""), [path]) == [path]


def test_error_when_input_invalid(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """paths が空だと 422 を返す（異常系）。"""
    # 準備
    env = make_server(make_source("sample", sample_sync_files(unindexed=1)))
    # 実行
    response = _post(env, {"session_id": "s1", "paths": []})
    # 検証
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert any("paths" in item["path"] for item in response.json()["errors"])


def test_normal_when_docs_slots_full(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """文書の MCP の実行スロットが全て使用中でも、待たずに通知を返却する（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    release = threading.Event()
    blockers = [
        env.handlers.slots.docs_executor.submit(release.wait, WAIT_SEC) for _ in range(DOCS_WORKERS)
    ]
    # 実行
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_post, env, {"session_id": "s1", "paths": [path]})
        response = future.result(timeout=WAIT_SEC)
        # 合図を出す前に応答したか
        answered_before_release = not release.is_set()
        release.set()
    for blocker in blockers:
        blocker.result(timeout=WAIT_SEC)
    # 検証
    assert answered_before_release
    assert response.status_code == 200
    assert response.json()["notices"] == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]


def test_normal_when_judges_busy(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """判定の子プロセスが全て使用中なら、空くまで待ってから通知を返却する（正常系）。"""
    # 準備
    folder = tmp_path / "judge"
    monkeypatch.setattr(main_module, "JudgePool", lambda: _judges(folder, HELD))
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    # 実行
    with ThreadPoolExecutor(max_workers=JUDGE_PROCESSES + 1) as pool:
        busy = [
            pool.submit(_post, env, {"session_id": f"busy{index}", "paths": [path]})
            for index in range(JUDGE_PROCESSES)
        ]
        _wait_entered(folder, JUDGE_PROCESSES)
        waiting = pool.submit(_post, env, {"session_id": "s1", "paths": [path]})
        time.sleep(0.5)
        answered_before_release = waiting.done()
        (folder / "gate").touch()
        response = waiting.result(timeout=WAIT_SEC)
        busy_codes = [future.result(timeout=WAIT_SEC).status_code for future in busy]
    # 検証
    assert answered_before_release is False
    assert response.status_code == 200
    assert response.json()["notices"] == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]
    assert busy_codes == [200, 200]


def test_normal_when_disconnected(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    serve_in_thread: Callable[[FastAPI, int], None],
    free_port: Callable[[], int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """応答の前に切断された要求のパスは通知済みに記録せず、次の要求で通知する（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    folder = tmp_path / "judge"
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    port = free_port()
    serve_in_thread(
        build_app(dataclasses.replace(env.handlers, judges=_judges(folder, HELD))), port
    )
    path, other = str(sample.folder / "src/a.py"), str(sample.folder / "src/extra0.py")
    # 実行（文書 1 の判定を止めたまま接続を閉じ、切断した要求が終わってから合図を出す）
    with _send(port, {"session_id": "s1", "paths": [path, other]}):
        _wait_entered(folder, 1)
    wait_for(lambda: len(_record_lines(caplog)) == 1, "切断した要求が終わらなかった")
    (folder / "gate").touch()
    cancelled = _record_lines(caplog)[0]
    notices = _post_to(port, {"session_id": "s1", "paths": [path]})
    # 検証
    assert "outcome=cancelled" in cancelled
    assert notices == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]
    # 文書 2 の判定は動かない
    assert _entered(folder) == [path, path]


def test_normal_when_disconnected_before_received(
    make_source: Callable[..., SourceSpec],
    write_settings: Callable[..., Path],
    free_port: Callable[[], int],
    start_serve: Callable[..., subprocess.Popen[str]],
    wait_until_serving: Callable[..., None],
) -> None:
    """サーバーが受け取る前に切断された要求のパスも、通知済みに記録しない（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    settings = write_settings(sample)
    log = settings.parent / "state" / "logs" / "project-index.log"
    port = free_port()
    process = start_serve(settings, port)
    wait_until_serving(process, port)
    path = str(sample.folder / "src/a.py")
    # 配信元の読み込みの間は通知しないため、別のセッションで通知が返るまで待つ
    wait_for(
        lambda: len(_post_to(port, {"session_id": "ready", "paths": [path]})) == 1,
        "配信元の読み込みが終わらなかった",
    )
    # 実行
    with _paused(process), _send(port, {"session_id": "s1", "paths": [path]}):
        pass
    wait_for(
        lambda: "outcome=cancelled" in log.read_text(encoding="utf-8"),
        "切断した要求が終わらなかった",
    )
    notices = _post_to(port, {"session_id": "s1", "paths": [path]})
    # 検証
    assert notices == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]


def test_normal_when_judge_exited(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """判定の子プロセスが終了していたら、再起動して判定する（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    judges = started_judges(os.getpid())
    _kill(judges)
    wait_judges_reaped(judges)
    # 実行
    response = _post(env, {"session_id": "s1", "paths": [path]})
    # 検証
    assert response.status_code == 200
    assert response.json()["notices"] == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]


@pytest.mark.parametrize(
    ("before", "cause"),
    [
        pytest.param(EXITS_ONCE, "終了コード 3", id="exited"),
        pytest.param(RAISES_ONCE, "判定できない", id="raised"),
    ],
)
def test_normal_when_judge_failed(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    before: str,
    cause: str,
) -> None:
    """判定が失敗したパスは通知せず、次の要求で通知する（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(main_module, "JudgePool", lambda: _judges(tmp_path / "judge", before))
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    # 実行
    first = _post(env, {"session_id": "s1", "paths": [path]})
    second = _post(env, {"session_id": "s1", "paths": [path]})
    # 検証
    records = _record_lines(caplog)
    assert first.status_code == 200
    assert first.json() == {"notices": [], "additional_context": ""}
    assert "outcome=error" in records[0]
    # 原因がエラーログに残る
    assert path in caplog.text
    assert cause in caplog.text
    assert second.json()["notices"] == [
        {"path": path, "source": "sample", "action": "update_row", "files_yaml": "src/files.yaml"}
    ]
    assert "outcome=ok" in records[1]


def test_normal_when_same_path_in_parallel(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じ会話の並行する要求が同じパスを判定しても、1 つの要求のみが通知する（正常系）。"""
    # 準備
    folder = tmp_path / "judge"
    monkeypatch.setattr(main_module, "JudgePool", lambda: _judges(folder, HELD))
    sample = make_source("sample", sample_sync_files(unindexed=1))
    env = make_server(sample)
    path = str(sample.folder / "src/a.py")
    body: dict[str, object] = {"session_id": "s1", "paths": [path]}
    # 実行
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_post, env, body) for _ in range(2)]
        _wait_entered(folder, 2)
        (folder / "gate").touch()
        responses = [future.result(timeout=WAIT_SEC) for future in futures]
    # 検証
    counts = sorted(
        len(objects(cast("YamlObject", response.json())["notices"])) for response in responses
    )
    assert [response.status_code for response in responses] == [200, 200]
    assert counts == [0, 1]
