"""複数の文書の検査の並列の起動の単体テスト。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from project_index.features.validation.check_slots import CHECK_CONCURRENCY
from project_index.features.validation.parallel_checks import (
    check_markdown_documents,
    check_scripts,
)

from project_index.features.sources.types import DocumentTable, ScriptEntry
from project_index.features.validation import parallel_checks as parallel_module
from project_index.features.validation import service as service_module
from project_index.features.validation.service import DocumentChecker
from project_index.integrations.mdmark import MdmarkFinding, MdmarkUnavailableError
from project_index.shared.child_process import ScriptResult
from project_index.shared.deadline import Deadline
from project_index.shared.errors import WriteDeadlineExceededError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import ServedSource, SourceConfig
    from project_index.shared.json_types import YamlObject

MARKDOWN: YamlObject = {"type": "string", "contentMediaType": "text/markdown"}
CHECK_MARKDOWN = "project_index.features.validation.markdown.check_markdown"


@pytest.fixture
def make_checked_target(
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """検査の行を持つ配信元の読み書きの場所を作る関数を返却する。"""

    def _make(*validators: ScriptEntry) -> Target:
        table = DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            validators=[entry.id for entry in validators],
        )
        config = make_source_config(documents=[table], validators=list(validators))
        return make_target(make_served_source(config=config))

    return _make


def _checker(schema: YamlObject) -> DocumentChecker:
    """決めたスキーマを返却する文書のストアの偽物で、文書の検査を作る。"""

    def fixed_schema(_target: object, _kind: str) -> YamlObject:
        return schema

    store = SimpleNamespace(schema=fixed_schema, row_schema=fixed_schema)
    return DocumentChecker(store, timeout_sec=10)  # pyright: ignore[reportArgumentType]


def _expired() -> Deadline:
    return Deadline(
        limit_sec=32, started=0, key="timeouts.docs_mcp_write_deadline_sec", clock=lambda: 100
    )


def test_check_scripts(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文書と検査の順に違反をまとめる（正常系）。"""
    # 準備
    delays = {"1 v1": 0.06}

    def fake(run: Sequence[str], *, stdin: str, **_kwargs: object) -> ScriptResult:
        name = f"{stdin} {run[0]}"
        time.sleep(delays.get(name, 0))
        return ScriptResult(stdout=f'[{{"rule": "{name}"}}]', stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake)
    target = make_checked_target(
        ScriptEntry(id="v1", run=["v1"], on=["write"]),
        ScriptEntry(id="v2", run=["v2"], on=["write"], input="document"),
    )
    documents = [make_document(kind="rules", id=number, body=number) for number in ("1", "2", "3")]
    # 実行
    result = check_scripts(_checker({}), target, documents, deadline=None)
    # 検証
    assert [[violation.rule.split(": ")[-1] for violation in found] for found in result] == [
        ["1 v1", "1 v2"],
        ["2 v1", "2 v2"],
        ["3 v1", "3 v2"],
    ]


def test_check_scripts_when_not_target(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """まとめての入力・読み取りの時点の検査を起動しない（正常系）。"""
    # 準備
    calls: list[object] = []

    def fake(run: Sequence[str], **_kwargs: object) -> ScriptResult:
        calls.append(run)
        return ScriptResult(stdout="[]", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake)
    target = make_checked_target(
        ScriptEntry(id="batch", run=["batch"], on=["write"], input="documents"),
        ScriptEntry(id="read", run=["read"], on=["read"]),
    )
    # 実行
    result = check_scripts(_checker({}), target, [make_document(kind="rules")], deadline=None)
    # 検証
    assert calls == []
    assert result == [[]]


def test_check_scripts_when_deadline_passed(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期限を過ぎたら残りを起動しない（異常系）。"""
    # 準備
    calls: list[object] = []

    def fake(run: Sequence[str], **_kwargs: object) -> ScriptResult:
        calls.append(run)
        return ScriptResult(stdout="[]", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake)
    target = make_checked_target(ScriptEntry(id="v", run=["v"], on=["write"]))
    documents = [make_document(kind="rules", id=str(number)) for number in range(10)]
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        check_scripts(_checker({}), target, documents, deadline=_expired())
    assert calls == []


def test_check_markdown_documents(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """違反を文書とキーのパスの順にまとめる（正常系）。"""
    # 準備
    delays = {"1a": 0.06, "1b": 0.03}

    def fake(text: str, **_kwargs: object) -> list[MdmarkFinding]:
        time.sleep(delays.get(text, 0))
        return [MdmarkFinding(line=1, kind="syntax_warning", message=text)]

    monkeypatch.setattr(CHECK_MARKDOWN, fake)
    checker = _checker({"type": "object", "properties": {"a": MARKDOWN, "b": MARKDOWN}})
    items = [
        (make_document(kind="rules", id="1", data={"a": "1a", "b": "1b"}), None),
        (make_document(kind="rules", id="2", data={"a": "2a", "b": "2b"}), None),
    ]
    # 実行
    result = check_markdown_documents(
        checker, make_checked_target(), items, stopped=None, deadline=None
    )
    # 検証
    assert [[(row.path, row.fix) for row in found.violations] for found in result] == [
        [("a", "1a"), ("b", "1b")],
        [("a", "2a"), ("b", "2b")],
    ]


def test_check_markdown_documents_when_no_markdown_key(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Markdown のキーを持たない種類は、値を求めない（正常系）。"""
    # 準備
    calls: list[object] = []

    def fake(*args: object, **_kwargs: object) -> dict[str, str]:
        calls.append(args)
        return {}

    monkeypatch.setattr(parallel_module, "changed_markdown", fake)
    monkeypatch.setattr(CHECK_MARKDOWN, fake)
    checker = _checker({"type": "object", "properties": {"a": {"type": "string"}}})
    items = [(make_document(kind="rules", id=name, data={"a": "x"}), None) for name in "123"]
    # 実行
    result = check_markdown_documents(
        checker, make_checked_target(), items, stopped=None, deadline=None
    )
    # 検証
    assert calls == []
    assert [(found.violations, found.unchecked) for found in result] == [
        ([], []),
        ([], []),
        ([], []),
    ]


def test_check_markdown_documents_when_stopped_midway(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """止めた後は、起動していない値のみを飛ばす（正常系）。"""
    # 準備
    together = threading.Barrier(CHECK_CONCURRENCY)
    stopping = threading.Event()

    def fake(text: str, **_kwargs: object) -> list[MdmarkFinding]:
        together.wait(10)
        if text == "0":
            stopping.set()
            msg = "止めた"
            raise MdmarkUnavailableError(msg, continuable=False)
        stopping.wait(10)
        # 1 件目の結果が共有の理由に入るまで、枠を持ったままにする
        time.sleep(0.1)
        return []

    monkeypatch.setattr(CHECK_MARKDOWN, fake)
    checker = _checker({"type": "object", "properties": {"a": MARKDOWN}})
    count = CHECK_CONCURRENCY + 2
    items = [
        (make_document(kind="rules", id=str(number), data={"a": str(number)}), None)
        for number in range(count)
    ]
    # 実行
    result = check_markdown_documents(
        checker, make_checked_target(), items, stopped=None, deadline=None
    )
    # 検証
    reasons = [[row.reason for row in found.unchecked] for found in result]
    assert reasons == [["止めた"], [], [], [], ["止めた"], ["止めた"]]
    assert {found.stopped for found in result} == {"止めた"}
