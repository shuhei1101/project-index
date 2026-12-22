"""操作の振り分けと書き込みの前後の確認の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.sources.types import (
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.write import dispatch as dispatch_module
from project_index.features.write.dispatch import apply_operations, run_generators
from project_index.features.write.operations import ReplaceOp, UpdateOp
from project_index.features.write.session import WriteSession
from project_index.features.write.types import WriteResultItem
from project_index.shared.child_process import ScriptResult
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
    WriteDeadlineExceededError,
)
from tests.unit.project_index.features.write.conftest import FakeChecker, expire_when

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker

CONFIG_COMMIT = "1111111111111111111111111111111111111111"


@pytest.fixture
def recorded_ats(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """リビジョンを指定したスクリプトの実行を差し替え、受け取った `at` を記録する並びを返却する。"""
    ats: list[object] = []

    def fake_run_script_at(run: Sequence[str], **kwargs: object) -> ScriptResult:
        ats.append(kwargs.get("at"))
        return ScriptResult(stdout="", stderr="")

    monkeypatch.setattr(dispatch_module, "run_script_at", fake_run_script_at)
    return ats


@pytest.fixture
def generator_source(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """`config_commit` を持つ Git の配信元（生成 `index` を 1 つ持つ）を返す。"""
    root = tmp_path / "sample"
    config = make_source_config(
        generators=[ScriptEntry(id="index", run=["python3", "scripts/index.py"])]
    )
    return make_served_source(
        root=root,
        config=config,
        is_git=True,
        repo_root=root,
        main_root=root,
        config_commit=CONFIG_COMMIT,
    )


def _table() -> DocumentTable:
    """`after_write` に生成 `index` を持つ種類の行を返却する。"""
    return DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        after_write=["index"],
    )


def test_run_generators_when_config_commit(
    generator_source: ServedSource,
    make_target: Callable[..., Target],
    recorded_ats: list[object],
) -> None:
    """クローン本体の書く場所は commit のスクリプトで生成を動かす（正常系）。"""
    # 準備
    target = make_target(generator_source)
    # 実行
    run_generators(target, [_table()], [Path("docs/rule/doc-1.yaml")], timeout_sec=10)
    # 検証
    assert recorded_ats == [(generator_source.root, CONFIG_COMMIT)]


def test_run_generators_when_worktree(
    tmp_path: Path,
    generator_source: ServedSource,
    make_target: Callable[..., Target],
    recorded_ats: list[object],
) -> None:
    """ワークツリーの書く場所は作業ツリーのスクリプトで生成を動かす（正常系）。"""
    # 準備
    worktree = tmp_path / "sample" / ".claude" / "worktrees" / "x"
    target = make_target(generator_source, base=worktree, worktree=worktree)
    # 実行
    run_generators(target, [_table()], [Path("docs/rule/doc-1.yaml")], timeout_sec=10)
    # 検証
    assert recorded_ats == [None]


# apply_operations（まとめての入力の検査）

BATCH_IDS = ("a", "b", "c")


@pytest.fixture
def batch_session(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> WriteSession:
    """文書 `a`・`b`・`c` を持つ作業状態を返却する（操作 1 件の適用は、文書の本文を書き換える偽物）。"""
    target = make_target(make_served_source(root=tmp_path / "sample"))
    originals = [make_document(id=doc_id, body=f"id: {doc_id}\n") for doc_id in BATCH_IDS]

    def load(_target: object) -> SimpleNamespace:
        return SimpleNamespace(documents=originals)

    store = SimpleNamespace(load=load)
    session = WriteSession(store=store, target=target)  # pyright: ignore[reportArgumentType]
    table = _table()

    def fake_apply_one(
        session: WriteSession, checker: object, operation: UpdateOp, index: int, *args: object
    ) -> list[tuple[WriteResultItem, DocumentTable]]:
        doc_id = operation.id or ""
        session.docs = {
            **session.docs,
            doc_id: make_document(id=doc_id, body=f"id: {doc_id}\nupdated: true\n"),
        }
        return [(WriteResultItem(index=index, id=doc_id, status="updated"), table)]

    monkeypatch.setattr(dispatch_module, "apply_one", fake_apply_one)
    return session


def _batch_checker(violating: Callable[[int], set[str]]) -> tuple[DocumentChecker, list[list[str]]]:
    """`check_batch` の呼び出しを記録し、`violating(回数)` の ID の文書に違反を返却する偽物の検査を作る。"""
    calls: list[list[str]] = []

    def check_batch(
        target: object, documents: Sequence[Document], **kwargs: object
    ) -> list[list[Violation]]:
        calls.append([document.id for document in documents])
        ids = violating(len(calls))
        return [
            [Violation(path="name", rule="batch: NG")] if document.id in ids else []
            for document in documents
        ]

    return cast("DocumentChecker", SimpleNamespace(check_batch=check_batch)), calls


def _updates() -> list[UpdateOp]:
    return [UpdateOp(op="update", id=doc_id) for doc_id in BATCH_IDS]


NOW = datetime(2026, 12, 15, tzinfo=UTC)


def test_apply_operations_when_batch_validator(batch_session: WriteSession) -> None:
    """まとめての入力の検査を全ての操作の後に 1 回実行する（正常系）。"""
    # 準備
    checker, calls = _batch_checker(lambda _count: set())
    # 実行
    applied = apply_operations(batch_session, checker, list(_updates()), {}, NOW, atomic=True)
    # 検証
    assert calls == [list(BATCH_IDS)]
    assert applied.failures == []


def test_apply_operations_when_batch_violation_atomic(batch_session: WriteSession) -> None:
    """`atomic` は違反のあった操作を失敗にする（正常系）。"""
    # 準備
    checker, _ = _batch_checker(lambda _count: {"b"})
    # 実行
    applied = apply_operations(batch_session, checker, list(_updates()), {}, NOW, atomic=True)
    # 検証
    assert [index for index, _ in applied.failures] == [1]
    assert isinstance(applied.failures[0][1], ValidationFailedError)
    statuses = {item.index: item.status for item in applied.results}
    assert statuses[1] == "failed"


def test_apply_operations_when_batch_violation_not_atomic(batch_session: WriteSession) -> None:
    """`atomic` でなければ違反のあった操作を除いて適用し直す（正常系）。"""
    # 準備
    checker, calls = _batch_checker(lambda count: {"b"} if count == 1 else set())
    # 実行
    applied = apply_operations(batch_session, checker, list(_updates()), {}, NOW, atomic=False)
    # 検証
    assert len(calls) == 2
    assert calls[1] == ["a", "c"]
    statuses = {item.index: item.status for item in applied.results}
    assert statuses == {0: "updated", 1: "failed", 2: "updated"}
    assert batch_session.docs["b"].body == "id: b\n"
    assert batch_session.docs["a"].body == "id: a\nupdated: true\n"


def test_apply_operations_when_deadline_passed(batch_session: WriteSession) -> None:
    """操作の途中で書き込みの期限を過ぎたら、残りの操作を適用せずに止める（異常系）。"""
    # 準備
    checker, calls = _batch_checker(lambda _count: set())
    expire_when(batch_session, lambda: batch_session.docs["a"].body == "id: a\nupdated: true\n")
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        apply_operations(batch_session, checker, list(_updates()), {}, NOW, atomic=False)
    assert batch_session.docs["b"].body == "id: b\n"
    assert batch_session.docs["c"].body == "id: c\n"
    assert calls == []


def test_apply_operations_when_reapplied_twice(
    make_session: Callable[[dict[str, str]], WriteSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """適用し直しが 2 回起きても、合格した操作のみを残す（正常系）。"""
    # 準備
    session = make_session(
        {f"rules/{doc_id}.yaml": f"id: {doc_id}\nname: 旧\n" for doc_id in BATCH_IDS}
    )
    violating, calls = _batch_checker(lambda count: {1: {"b"}, 2: {"c"}}.get(count, set()))
    checker = FakeChecker()
    monkeypatch.setattr(checker, "check_batch", violating.check_batch)
    operations = [
        ReplaceOp(
            op="replace",
            id=doc_id,
            expected_version=session.docs[doc_id].version,
            content=f"id: {doc_id}\nname: 新\n",
        )
        for doc_id in BATCH_IDS
    ]
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", checker), list(operations), {}, NOW, atomic=False
    )
    # 検証
    assert calls == [["a", "b", "c"], ["a", "c"], ["a"]]
    statuses = {item.index: item.status for item in applied.results}
    assert statuses == {0: "replaced", 1: "failed", 2: "failed"}
    assert list(session.pending) == ["rules/a.yaml"]
    assert {doc_id: document.data["name"] for doc_id, document in session.docs.items()} == {
        "a": "新",
        "b": "旧",
        "c": "旧",
    }
