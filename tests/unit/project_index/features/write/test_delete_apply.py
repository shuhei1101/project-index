"""削除の適用の単体テスト。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.write import delete_apply as delete_apply_module
from project_index.features.write.delete_apply import apply_deletes, remove_documents
from project_index.features.write.types import DeleteRequest, DeleteTarget
from project_index.shared.errors import (
    DocumentReferencedError,
    ValidationFailedError,
    Violation,
    WriteDeadlineExceededError,
)
from tests.unit.project_index.features.write.conftest import (
    FakeChecker,
    expire_when,
    sqlite_document,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession

RULES = {
    "rules/a.yaml": "id: a\nname: A\n",
    "rules/b.yaml": "id: b\nname: B\n",
    "rules/c.yaml": "id: c\nname: C\n",
}
INDEX = """files:
  - id: f1
    name: F1
    path: f1.md
  - id: f2
    name: F2
    path: f2.md
  - id: f3
    name: F3
    path: f3.md
"""
FILES = {
    "files/index.yaml": INDEX,
    "files/f1.md": "1\n",
    "files/f2.md": "2\n",
    "files/f3.md": "3\n",
}


def test_remove_documents_when_deadline_passed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """`records` の文書を除く途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    session = make_session(FILES)
    expire_when(session, lambda: bool(session.pending))
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        remove_documents(session, list(session.docs.values()))
    assert sorted(session.docs) == ["f1", "f2"]
    assert (session.target.base / "files/index.yaml").read_text(encoding="utf-8") == INDEX


def test_remove_documents_when_deadline_passed_in_files(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """1 ファイル 1 文書の文書を消す途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    session = make_session(RULES)
    expire_when(session, lambda: bool(session.pending))
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        remove_documents(session, list(session.docs.values()))
    assert session.pending == {"rules/a.yaml": None}
    assert (session.target.base / "rules/a.yaml").exists()


def test_remove_documents_when_deadline_passed_in_bodies(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """本文のファイルの確認の途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    session = make_session(FILES)
    expire_when(session, lambda: sorted(session.docs) == ["f1"])
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        remove_documents(session, [session.docs["f2"], session.docs["f3"]])
    assert session.bodies == {}
    assert (session.target.base / "files/f2.md").exists()


def test_apply_deletes_when_deadline_passed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """削除の対象の確認の途中で期限を過ぎたら、`atomic` によらず全体を止める（異常系）。"""
    # 準備
    session = make_session(RULES)
    checks: list[int] = []

    def expired() -> bool:
        checks.append(1)
        return len(checks) > 1

    expire_when(session, expired)
    checker = FakeChecker()
    request = DeleteRequest(
        targets=[
            DeleteTarget(id="a", expected_version=session.docs["a"].version),
            DeleteTarget(id="b", expected_version=session.docs["b"].version),
            DeleteTarget(id="c", expected_version=session.docs["c"].version),
        ],
        atomic=False,
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        apply_deletes(session, cast("DocumentChecker", checker), request)
    assert checker.deleted == []


def test_apply_deletes_when_deadline_passed_in_unlinks(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """参照の除外の途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    related = "related:\n  - to: a\n    type: references\n"
    session = make_session(
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "rules/b.yaml": f"id: b\nname: B\n{related}",
            "rules/c.yaml": f"id: c\nname: C\n{related}",
        }
    )
    expire_when(session, lambda: bool(session.pending))
    request = DeleteRequest(
        targets=[DeleteTarget(id="a", expected_version=session.docs["a"].version)],
        on_referenced="unlink",
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        apply_deletes(session, cast("DocumentChecker", FakeChecker()), request)
    assert list(session.pending) == ["rules/b.yaml"]


def test_apply_deletes_when_unlink_violations(
    make_session: Callable[[dict[str, str]], WriteSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """参照元の順で最初の違反を返却する（異常系）。"""
    # 準備
    related = "related:\n  - to: a\n    type: references\n"
    session = make_session(
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "rules/b.yaml": f"id: b\nname: B\n{related}",
            "rules/c.yaml": f"id: c\nname: C\n{related}",
            "rules/d.yaml": f"id: d\nname: D\n{related}",
        }
    )
    scripts: list[list[str]] = []

    def fake_scripts(
        _checker: object, _target: object, documents: Sequence[Document], **_kwargs: object
    ) -> list[list[Violation]]:
        scripts.append([document.id for document in documents])
        return [
            [Violation(path="name", rule="スクリプト")] if document.id == "c" else []
            for document in documents
        ]

    def fake_rules(_target: object, document: Document, **_kwargs: object) -> list[Violation]:
        return [Violation(path="name", rule="スキーマ")] if document.id == "d" else []

    monkeypatch.setattr(delete_apply_module, "check_scripts", fake_scripts)
    checker = FakeChecker()
    monkeypatch.setattr(checker, "check_rules", fake_rules)
    request = DeleteRequest(
        targets=[DeleteTarget(id="a", expected_version=session.docs["a"].version)],
        on_referenced="unlink",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError, match="検査に通らない操作があります: 1 件") as raised:
        apply_deletes(session, cast("DocumentChecker", checker), request)
    assert scripts == [["b", "c", "d"]]
    assert [violation.rule for violation in raised.value.violations] == ["スクリプト"]


def test_apply_deletes_when_sqlite_referrer(make_session: Callable[..., WriteSession]) -> None:
    """SQLite の種類の参照元は、ファイルを読み込まず、参照を除外しない（正常系）。"""
    # 準備
    session = make_session(
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "rules/b.yaml": "id: b\nname: B\nrelated:\n  - to: a\n    type: references\n",
        },
        sqlite_rows=[sqlite_document("n1", "a")],
    )
    request = DeleteRequest(
        targets=[DeleteTarget(id="a", expected_version=session.docs["a"].version)],
        on_referenced="unlink",
    )
    # 実行
    deleted = apply_deletes(session, cast("DocumentChecker", FakeChecker()), request)
    # 検証
    assert [document.id for document in deleted.accepted] == ["a"]
    assert [doc_id for doc_id, _ in deleted.unlinked] == ["b"]
    assert deleted.unlink_plan == {"b": {"a"}}
    assert list(session.pending) == ["rules/b.yaml"]


def test_apply_deletes_when_sqlite_referrer_and_fail(
    make_session: Callable[..., WriteSession],
) -> None:
    """`on_referenced: fail` では、SQLite の種類の参照元がある文書の削除を拒否する（異常系）。"""
    # 準備
    session = make_session(
        {"rules/a.yaml": "id: a\nname: A\n"}, sqlite_rows=[sqlite_document("n1", "a")]
    )
    request = DeleteRequest(
        targets=[DeleteTarget(id="a", expected_version=session.docs["a"].version)],
        on_referenced="fail",
    )
    # 実行・検証
    with pytest.raises(DocumentReferencedError, match="n1 から参照されています") as raised:
        apply_deletes(session, cast("DocumentChecker", FakeChecker()), request)
    assert raised.value.referrers == ["n1"]
