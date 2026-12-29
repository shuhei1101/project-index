"""書き換えた文書の検査と記録の単体テスト。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.sources.types import DocumentTable
from project_index.features.validation.markdown import MarkdownCheck, UncheckedKey
from project_index.features.write import document_check as document_check_module
from project_index.features.write.document_check import check_and_commit
from project_index.features.write.session import WriteSession
from project_index.shared.errors import ValidationFailedError, Violation
from tests.unit.project_index.features.write.conftest import FILES, ITEMS

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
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

    def __init__(
        self,
        violations: list[Violation] | None = None,
        *,
        rules: list[Violation] | None = None,
        markdown: MarkdownCheck | None = None,
    ) -> None:
        self.violations = violations or []
        self.rules = rules or []
        self.markdown = markdown or MarkdownCheck(violations=[], unchecked=[], stopped=None)
        # `check_markdown` が受けた、止めた理由
        self.stopped: list[object] = []
        self.checks = 0
        self.markdowns = 0
        self.store = SimpleNamespace(row_schema=_empty_schema)

    def check(self, *args: object, **kwargs: object) -> list[Violation]:
        self.checks += 1
        return list(self.violations)

    def check_rules(self, *args: object, **kwargs: object) -> list[Violation]:
        return list(self.rules)

    def check_markdown(self, *args: object, **kwargs: object) -> MarkdownCheck:
        self.markdowns += 1
        self.stopped.append(kwargs["stopped"])
        return self.markdown


def _check(
    session: WriteSession, checker: _FakeChecker, text: str = TEXT
) -> tuple[Document, list[UncheckedKey]]:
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


def test_check_and_commit_when_deferring(session: WriteSession) -> None:
    """スクリプトと mdmark の点検を後に回す（正常系）。"""
    # 準備
    checker = _FakeChecker()
    session.checks.deferring = True
    # 実行
    document, unchecked = _check(session, checker)
    # 検証
    assert (checker.checks, checker.markdowns) == (0, 0)
    assert [item.document for item in session.checks.pending] == [document]
    assert session.checks.pending[0].unchecked is unchecked
    assert session.pending[PATH] == TEXT


def test_check_and_commit_when_deferring_rule_violation(session: WriteSession) -> None:
    """スキーマの違反がある文書は、その場でスクリプトまで検査する（異常系）。"""
    # 準備
    rule = Violation(path="name", rule="スキーマ")
    script = Violation(path="name", rule="スクリプト")
    checker = _FakeChecker([rule, script], rules=[rule])
    session.checks.deferring = True
    # 実行・検証
    with pytest.raises(ValidationFailedError, match="検査に通らない操作があります: 2 件") as raised:
        _check(session, checker)
    assert [violation.rule for violation in raised.value.violations] == ["スキーマ", "スクリプト"]
    assert session.checks.pending == []


STOPPED = MarkdownCheck(
    violations=[], unchecked=[UncheckedKey(path="body", reason="止めた")], stopped="止めた"
)


def test_check_and_commit_when_markdown_stopped(session: WriteSession) -> None:
    """mdmark を止めた結果も使い回す（正常系）。"""
    # 準備
    checker = _FakeChecker(markdown=STOPPED)
    before = session.snapshot()
    # 実行
    _, first = _check(session, checker)
    session.restore(before)
    _, second = _check(session, checker)
    # 検証
    assert checker.markdowns == 1
    assert first == second == STOPPED.unchecked


def test_check_and_commit_when_markdown_stopped_before(session: WriteSession) -> None:
    """mdmark を止めた理由を、後の文書の点検へ引き継ぐ（正常系）。"""
    # 準備
    checker = _FakeChecker(markdown=STOPPED)
    # 実行
    _check(session, checker)
    _check(session, checker, "id: a\nname: B\n")
    # 検証
    assert checker.stopped == [None, "止めた"]
    assert session.checks.markdown_stopped == "止めた"


LISTS = "lists/index.yaml"


def _append(
    session: WriteSession,
    checker: _FakeChecker,
    element: YamlObject,
    *,
    table: DocumentTable = ITEMS,
    path: str = LISTS,
    bodies: dict[str, str] | None = None,
) -> tuple[Document, object]:
    return document_check_module.check_and_append(
        session, cast("DocumentChecker", checker), table, path, element, bodies=bodies or {}
    )


def _values(document: Document) -> dict[str, object]:
    """ファイル全体から組み立てた文書と比べる項目。"""
    return {
        "id": document.id,
        "record_index": document.record_index,
        "data": document.data,
        "body": document.body,
        "version": document.version,
        "metadata": document.metadata,
    }


@pytest.mark.parametrize(
    ("files", "table", "path", "element", "bodies"),
    [
        pytest.param(
            {LISTS: "items:\n  - id: a\n    name: A\n  - id: b\n    name: B\n"},
            ITEMS,
            LISTS,
            {"id": "c", "name": "C", "tags": ["x", "y"]},
            {},
            id="with_id",
        ),
        pytest.param(
            {LISTS: "items:\n  - name: A\n  - name: B\n"},
            ITEMS,
            LISTS,
            {"name": "C"},
            {},
            id="without_id",
        ),
        pytest.param(
            {
                "files/index.yaml": "files:\n  - path: a.md\n  - path: b.md\n",
                "files/a.md": "A\n",
                "files/b.md": "B\n",
            },
            FILES,
            "files/index.yaml",
            {"path": "c.md", "name": "C"},
            {"files/c.md": "C の本文\n"},
            id="body_file",
        ),
    ],
)
def test_check_and_append(
    make_session: Callable[..., WriteSession],
    files: dict[str, str],
    table: DocumentTable,
    path: str,
    element: YamlObject,
    bodies: dict[str, str],
) -> None:
    """追加する要素のみを文書にし、ファイル全体から組み立てた文書と同じになる（正常系）。"""
    # 準備
    session = make_session(files, (table,))
    # 実行
    document, _ = _append(session, _FakeChecker(), element, table=table, path=path, bodies=bodies)
    # 検証
    whole = session.build(path, session.text(path), table)
    assert document.record_index == 2
    assert _values(document) == _values(whole[2])


def test_check_and_append_when_violation(make_session: Callable[..., WriteSession]) -> None:
    """違反がある要素を保持しない（異常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - id: a\n    name: A\n"}, (ITEMS,))
    checker = _FakeChecker([Violation(path="name", rule="NG")])
    # 実行・検証
    with pytest.raises(ValidationFailedError, match="検査に通らない操作があります: 1 件"):
        _append(session, checker, {"id": "b", "name": "B"}, bodies={"lists/b.md": "B\n"})
    assert list(session.docs) == ["a"]
    assert session.bodies == {}
    assert session.appends.has(LISTS) is False


def test_check_and_append_when_same_input(make_session: Callable[..., WriteSession]) -> None:
    """同じ番号の同じ要素の検査の結果を使い回す（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - id: a\n    name: A\n"}, (ITEMS,))
    checker = _FakeChecker()
    before = session.snapshot()
    # 実行
    first = _append(session, checker, {"id": "b", "name": "B"})
    session.restore(before)
    second = _append(session, checker, {"id": "b", "name": "B"})
    # 検証
    assert checker.checks == 1
    assert first == second


def test_check_and_append_when_other_element_has_split_flow_key(
    make_session: Callable[..., WriteSession],
) -> None:
    """ほかの要素の分かれたフローのキーは、追加する要素の違反にしない（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - id: a\n    meta: {a: 1, b}\n"}, (ITEMS,))
    # 実行
    document, _ = _append(session, _FakeChecker(), {"id": "b", "name": "B"})
    # 検証
    assert document.id == "b"
    assert session.appends.has(LISTS) is True
