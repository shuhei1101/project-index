"""書き換えた文書の検査と記録の単体テスト。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.sources.types import DocumentTable
from project_index.features.validation.markdown import MarkdownCheck
from project_index.features.write import document_check as document_check_module
from project_index.features.write.document_check import check_and_commit
from project_index.features.write.session import WriteSession
from project_index.shared.errors import ValidationFailedError, Violation

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.sources.types import ServedSource
    from project_index.features.validation.service import DocumentChecker
    from project_index.shared.json_types import YamlObject

PATH = "rules/a.yaml"
TEXT = "id: a\nname: A\n"


def _table() -> DocumentTable:
    return DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml")


@pytest.fixture
def session(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> WriteSession:
    """文書を持たない配信元の作業状態を返却する。"""
    root = tmp_path / "sample"
    (root / "rules").mkdir(parents=True)
    target = make_target(make_served_source(root=root))

    def load(_target: object) -> SimpleNamespace:
        return SimpleNamespace(documents=[])

    store = SimpleNamespace(load=load)
    return WriteSession(store=store, target=target)  # pyright: ignore[reportArgumentType]


def _empty_schema(_target: object, _kind: str) -> YamlObject:
    return {}


class _FakeChecker:
    """`check`・`check_markdown` の呼び出しを数え、決めた違反を返却する文書の検査の偽物。"""

    def __init__(self, violations: list[Violation] | None = None) -> None:
        self.violations = violations or []
        self.checks = 0
        self.markdowns = 0
        self.store = SimpleNamespace(row_schema=_empty_schema)

    def check(self, *args: object, **kwargs: object) -> list[Violation]:
        self.checks += 1
        return list(self.violations)

    def check_markdown(self, *args: object, **kwargs: object) -> MarkdownCheck:
        self.markdowns += 1
        return MarkdownCheck(violations=[], unchecked=[], stopped=None)


def _check(session: WriteSession, checker: _FakeChecker, text: str = TEXT) -> object:
    return check_and_commit(
        session,
        cast("DocumentChecker", checker),
        _table(),
        PATH,
        text,
        index=None,
        doc_id=None,
        new=False,
        previous=None,
    )


def test_check_and_commit_when_same_input(session: WriteSession) -> None:
    """同じ入力の検査の結果を使い回す（正常系）。"""
    # 準備
    checker = _FakeChecker()
    before = session.snapshot()
    # 実行
    first = _check(session, checker)
    session.restore(before)
    second = _check(session, checker)
    # 検証
    assert checker.checks == 1
    assert checker.markdowns == 1
    assert first == second
    assert session.pending[PATH] == TEXT


def test_check_and_commit_when_same_input_violation(session: WriteSession) -> None:
    """同じ入力の違反も使い回す（異常系）。"""
    # 準備
    checker = _FakeChecker([Violation(path="name", rule="NG")])
    # 実行・検証
    for _ in range(2):
        with pytest.raises(ValidationFailedError):
            _check(session, checker)
    assert checker.checks == 1


def test_check_and_commit_when_text_differs(session: WriteSession) -> None:
    """内容が違えば検査し直す（正常系）。"""
    # 準備
    checker = _FakeChecker()
    before = session.snapshot()
    # 実行
    _check(session, checker)
    session.restore(before)
    _check(session, checker, "id: a\nname: B\n")
    # 検証
    assert checker.checks == 2


def test_check_and_commit_when_no_flow(
    session: WriteSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """フロー形式の括弧が無い内容は、構文の解析を省く（正常系）。"""
    # 準備
    calls: list[str] = []

    def fake(text: str, **_kwargs: object) -> list[object]:
        calls.append(text)
        return []

    monkeypatch.setattr(document_check_module, "flow_entries_without_value", fake)
    (session.target.base / PATH).write_text("id: a\nname: 前\n", encoding="utf-8")
    # 実行
    _check(session, _FakeChecker())
    # 検証
    assert calls == []
    assert session.pending[PATH] == TEXT


def test_check_and_commit_when_split_flow_key(session: WriteSession) -> None:
    """フロー形式で分かれたキーは違反のまま（異常系）。"""
    # 準備
    (session.target.base / PATH).write_text(TEXT, encoding="utf-8")
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        _check(session, _FakeChecker(), "id: a\nmeta: {a: 1, b}\n")
    assert [violation.path for violation in exc_info.value.violations] == ["meta.b"]
