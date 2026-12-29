"""content の構文の並列の確認の単体テスト。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.validation.check_slots import CheckSlots
from project_index.features.write import content_check as content_check_module
from project_index.features.write.content_check import check_contents, record_content_errors
from project_index.features.write.operations import ReplaceOp, UpdateOp
from project_index.shared.child_process import ScriptFailedError, ScriptResult
from project_index.shared.deadline import Deadline
from project_index.shared.errors import WriteDeadlineExceededError
from project_index.shared.yaml_io import YamlLoadError, load_roundtrip
from tests.unit.project_index.features.write.conftest import RULES, UNDATED, FakeChecker

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import Operation
    from project_index.features.write.session import WriteSession

CONTENTS = [
    "id: a\nname: A\n",
    "id: [a\n",
    "- a\n",
    "id: a\n\tname: A\n",
    "id: a\nid: b\n",
    "id: é😀\n",
]


def _check(contents: Sequence[str], deadline: Deadline | None = None) -> dict[str, object]:
    return {
        **check_contents(contents, slots=CheckSlots(), timeout_sec=30, deadline=deadline),
    }


def _position(error: object) -> tuple[object, object, object] | None:
    if error is None:
        return None
    failure = cast("YamlLoadError", error)
    return (failure.reason, failure.line, failure.column)


def _direct(content: str) -> tuple[object, object, object] | None:
    """同じプロセスで直接読み込んだ場合の誤り。"""
    try:
        load_roundtrip(content)
    except YamlLoadError as error:
        return _position(error)
    return None


@pytest.fixture
def worker_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """子プロセスを、全て読み込める結果を返却する偽物に差し替え、受け取った content を記録する並びを返却する。"""
    calls: list[list[str]] = []

    def fake(_run: Sequence[str], *, stdin: str, **_kwargs: object) -> ScriptResult:
        contents = cast("list[str]", json.loads(stdin))
        calls.append(contents)
        return ScriptResult(stdout=json.dumps([None] * len(contents)), stderr="")

    monkeypatch.setattr(content_check_module, "run_script", fake)
    return calls


def test_check_contents(monkeypatch: pytest.MonkeyPatch) -> None:
    """直接の読み込みと同じ誤りを返却する（正常系）。"""
    # 準備
    monkeypatch.setattr(content_check_module, "CONTENT_CHECK_MIN_CHARS", 1)
    # 実行
    result = _check(CONTENTS)
    # 検証
    assert {content: _position(error) for content, error in result.items()} == {
        content: _direct(content) for content in CONTENTS
    }
    assert result[CONTENTS[0]] is None
    assert isinstance(result[CONTENTS[1]], YamlLoadError)


def test_check_contents_when_small(
    worker_calls: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """少ない内容では子プロセスを起動しない（正常系）。"""
    # 準備
    monkeypatch.setattr(content_check_module, "CONTENT_CHECK_MIN_CHARS", 10)
    # 実行
    small = _check(["a: 1", "b: 23"])
    small_calls = len(worker_calls)
    enough = _check(["a: 1", "b: 234"])
    # 検証
    assert small == {}
    assert small_calls == 0
    assert enough == {"a: 1": None, "b: 234": None}
    assert worker_calls


def test_check_contents_when_worker_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """失敗した組を結果に含めない（正常系）。"""
    # 準備
    monkeypatch.setattr(content_check_module, "CONTENT_CHECK_MIN_CHARS", 1)

    def fake(run: Sequence[str], *, stdin: str, **_kwargs: object) -> ScriptResult:
        contents = cast("list[str]", json.loads(stdin))
        if "b: 1" in contents:
            raise ScriptFailedError(list(run), "失敗")
        return ScriptResult(stdout=json.dumps([None] * len(contents)), stderr="")

    monkeypatch.setattr(content_check_module, "run_script", fake)
    # 実行
    result = _check(["a: 1", "b: 1", "c: 1", "d: 1"])
    # 検証
    assert result == {"a: 1": None, "c: 1": None, "d: 1": None}


def test_check_contents_when_deadline_passed(
    worker_calls: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """期限を過ぎたら止める（異常系）。"""
    # 準備
    monkeypatch.setattr(content_check_module, "CONTENT_CHECK_MIN_CHARS", 1)
    expired = Deadline(
        limit_sec=32, started=0, key="timeouts.docs_mcp_write_deadline_sec", clock=lambda: 100
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        _check(["a: 1", "b: 1"], expired)
    assert worker_calls == []


def test_record_content_errors(
    make_session: Callable[..., WriteSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """適用の中で読み込みを省ける content のみを確認する（正常系）。"""
    # 準備
    session = make_session(
        {"undated/a.yaml": "id: a\nname: A\n", "rules/d.yaml": "id: d\nname: D\n"},
        (UNDATED, RULES),
    )
    received: list[list[str]] = []

    def fake(contents: Sequence[str], **_kwargs: object) -> dict[str, YamlLoadError | None]:
        received.append(list(contents))
        return dict.fromkeys(contents)

    monkeypatch.setattr(content_check_module, "check_contents", fake)
    operations: list[Operation] = [
        ReplaceOp(op="replace", id="a", expected_version="0", content="id: a\n"),
        ReplaceOp(op="replace", id="a", expected_version="0", data={"id": "a"}),
        ReplaceOp(op="replace", id="missing", expected_version="0", content="id: missing\n"),
        ReplaceOp(op="replace", id="d", expected_version="0", content="id: d\n"),
        UpdateOp(op="update", id="a", expected_version="0", set={"name": "B"}),
    ]
    # 実行
    record_content_errors(session, cast("DocumentChecker", FakeChecker()), operations)
    # 検証
    assert received == [["id: a\n"]]
    assert session.checks.content_errors == {"id: a\n": None}
