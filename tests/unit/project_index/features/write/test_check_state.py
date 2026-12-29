"""後で実行する検査の保持と実行の単体テスト。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from project_index.features.write.check_state import CheckState, PendingCheck, run_pending_checks

from project_index.features.validation.markdown import MarkdownCheck, UncheckedKey
from project_index.features.write import check_state as check_state_module
from project_index.shared.errors import Violation
from tests.unit.project_index.features.write.conftest import FakeChecker

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker

NG = Violation(path="name", rule="NG")
UNCHECKED = UncheckedKey(path="body", reason="止めた")


class _Checks:
    """並列の検査の偽物。受け取った文書の ID を記録し、`violating` の文書にスクリプトの違反を返却する。"""

    def __init__(self, *violating: str) -> None:
        self.scripts: list[list[str]] = []
        self.markdowns: list[list[str]] = []
        self._violating = violating

    def check_scripts(
        self, _checker: object, _target: object, documents: Sequence[Document], **_kwargs: object
    ) -> list[list[Violation]]:
        self.scripts.append([document.id for document in documents])
        return [[NG] if document.id in self._violating else [] for document in documents]

    def check_markdown_documents(
        self,
        _checker: object,
        _target: object,
        items: Sequence[tuple[Document, object]],
        **_kwargs: object,
    ) -> list[MarkdownCheck]:
        self.markdowns.append([document.id for document, _ in items])
        return [
            MarkdownCheck(violations=[], unchecked=[UNCHECKED], stopped="止めた") for _ in items
        ]


@pytest.fixture
def install_checks(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Checks]:
    """並列の検査を偽物に差し替える関数を返却する。"""

    def _install(*violating: str) -> _Checks:
        checks = _Checks(*violating)
        monkeypatch.setattr(check_state_module, "check_scripts", checks.check_scripts)
        monkeypatch.setattr(
            check_state_module, "check_markdown_documents", checks.check_markdown_documents
        )
        return checks

    return _install


@pytest.fixture
def target(make_served_source: Callable[..., object], make_target: Callable[..., Target]) -> Target:
    """書き込む場所を返却する。"""
    return make_target(make_served_source())


@pytest.fixture
def make_pending(make_document: Callable[..., Document]) -> Callable[[str, str], PendingCheck]:
    """後で実行する検査を作る関数を返却する。"""

    def _make(key: str, doc_id: str) -> PendingCheck:
        return PendingCheck(key=key, document=make_document(id=doc_id), previous=None, unchecked=[])

    return _make


def _run(state: CheckState, target: Target) -> bool:
    return run_pending_checks(state, cast("DocumentChecker", FakeChecker()), target, deadline=None)


def test_run_pending_checks(
    install_checks: Callable[..., _Checks],
    make_pending: Callable[[str, str], PendingCheck],
    target: Target,
) -> None:
    """同じ入力を 1 回のみ検査し、点検できなかったキーを結果の行へ入れる（正常系）。"""
    # 準備
    checks = install_checks()
    pending = [make_pending("k1", "a"), make_pending("k2", "b"), make_pending("k1", "a")]
    state = CheckState(pending=list(pending))
    # 実行
    violated = _run(state, target)
    # 検証
    assert violated is False
    assert checks.scripts == [["a", "b"]]
    assert checks.markdowns == [["a", "b"]]
    assert [item.unchecked for item in pending] == [[UNCHECKED], [UNCHECKED], [UNCHECKED]]
    assert state.pending == []
    assert state.markdown_stopped == "止めた"


def test_run_pending_checks_when_violation(
    install_checks: Callable[..., _Checks],
    make_pending: Callable[[str, str], PendingCheck],
    target: Target,
) -> None:
    """スクリプトの違反がある文書は、mdmark で点検しない（正常系）。"""
    # 準備
    checks = install_checks("a")
    state = CheckState(pending=[make_pending("k1", "a"), make_pending("k2", "b")])
    # 実行
    violated = _run(state, target)
    # 検証
    assert violated is True
    assert checks.markdowns == [["b"]]
    assert state.results == {"k1": ([NG], []), "k2": ([], [UNCHECKED])}


@pytest.mark.parametrize(
    ("violations", "expected"),
    [pytest.param([NG], True, id="violation"), pytest.param([], False, id="passed")],
)
def test_run_pending_checks_when_recorded(
    install_checks: Callable[..., _Checks],
    make_pending: Callable[[str, str], PendingCheck],
    target: Target,
    violations: list[Violation],
    expected: bool,  # noqa: FBT001
) -> None:
    """結果がある入力は検査しない（正常系）。"""
    # 準備
    checks = install_checks()
    state = CheckState(pending=[make_pending("k1", "a")], results={"k1": (violations, [])})
    # 実行
    violated = _run(state, target)
    # 検証
    assert violated is expected
    assert [document for call in checks.scripts for document in call] == []
    assert [document for call in checks.markdowns for document in call] == []
