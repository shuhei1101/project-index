"""操作の振り分けと書き込みの前後の確認の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override

import pytest

from project_index.features.sources.types import (
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.validation.markdown import MarkdownCheck, UncheckedKey
from project_index.features.write import check_state as check_state_module
from project_index.features.write import dispatch as dispatch_module
from project_index.features.write.dispatch import apply_operations, run_generators
from project_index.features.write.operations import CreateOp, RenameOp, ReplaceOp, UpdateOp
from project_index.features.write.session import WriteSession
from project_index.features.write.types import WriteResultItem
from project_index.shared.child_process import ScriptResult
from project_index.shared.deadline import Deadline
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
    WriteDeadlineExceededError,
)
from project_index.shared.hashing import value_hash
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip, load_yaml
from tests.unit.project_index.features.write.conftest import ITEMS, FakeChecker, expire_when

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ruamel.yaml.comments import CommentedMap

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import Operation
    from project_index.shared.json_types import YamlObject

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


def test_run_generators_when_respond_by_shorter(
    generator_source: ServedSource,
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """応答の上限の残りで止める場合は、応答の上限のキーを指定する（正常系）。"""
    # 準備
    received: list[dict[str, object]] = []

    def recording(_run: Sequence[str], **kwargs: object) -> ScriptResult:
        received.append(kwargs)
        return ScriptResult(stdout="", stderr="")

    monkeypatch.setattr(dispatch_module, "run_script_at", recording)
    respond_by = Deadline(
        limit_sec=5, started=0, key="timeouts.docs_mcp_response_sec", clock=lambda: 0
    )
    # 実行
    run_generators(
        make_target(generator_source),
        [_table()],
        [Path("docs/rule/doc-1.yaml")],
        timeout_sec=30,
        respond_by=respond_by,
    )
    # 検証
    assert received[0]["timeout_sec"] == 5
    assert received[0]["limit_key"] == "timeouts.docs_mcp_response_sec"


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


class _Scripts:
    """検査のスクリプトの偽物。`description` が NG の文書に違反を返却し、起動した文書の内容を記録する。"""

    def __init__(self) -> None:
        # 並べて起動した呼び出しごとの、文書の本文
        self.batches: list[list[str]] = []
        # その場で検査した文書の本文
        self.inline: list[str] = []

    def violations(self, document: Document) -> list[Violation]:
        ng = document.data.get("description") == "NG"
        return [Violation(path="description", rule="NG")] if ng else []

    def check_scripts(
        self, _checker: object, _target: object, documents: Sequence[Document], **_kwargs: object
    ) -> list[list[Violation]]:
        self.batches.append([document.body for document in documents])
        return [self.violations(document) for document in documents]

    def check(self, _target: object, document: Document, **_kwargs: object) -> list[Violation]:
        self.inline.append(document.body)
        return self.violations(document)


def _no_violations(*_args: object, **_kwargs: object) -> list[Violation]:
    return []


@pytest.fixture
def scripts(monkeypatch: pytest.MonkeyPatch) -> _Scripts:
    """並列の検査を偽物に差し替える（Markdown の値は、点検できなかったキー `body` を返却する）。"""
    scripts = _Scripts()

    def fake_markdown(
        _checker: object, _target: object, items: Sequence[object], **_kwargs: object
    ) -> list[MarkdownCheck]:
        unchecked = [UncheckedKey(path="body", reason="止めた")]
        return [MarkdownCheck(violations=[], unchecked=unchecked) for _ in items]

    monkeypatch.setattr(check_state_module, "check_scripts", scripts.check_scripts)
    monkeypatch.setattr(check_state_module, "check_markdown_documents", fake_markdown)
    return scripts


@pytest.fixture
def script_checker(scripts: _Scripts, monkeypatch: pytest.MonkeyPatch) -> DocumentChecker:
    """スキーマの違反が無く、その場の検査で偽物のスクリプトを使用する文書の検査を返却する。"""
    checker = FakeChecker()
    monkeypatch.setattr(checker, "check_rules", _no_violations)
    monkeypatch.setattr(checker, "check", scripts.check)
    return cast("DocumentChecker", checker)


@pytest.fixture
def applied_indexes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """操作 1 件の適用の呼び出しの添字を記録する並びを返却する。"""
    indexes: list[int] = []
    real = cast(
        "Callable[..., list[tuple[WriteResultItem, DocumentTable]]]", dispatch_module.apply_one
    )

    def recording(
        session: WriteSession,
        checker: DocumentChecker,
        operation: Operation,
        index: int,
        *args: object,
    ) -> list[tuple[WriteResultItem, DocumentTable]]:
        indexes.append(index)
        return real(session, checker, operation, index, *args)

    monkeypatch.setattr(dispatch_module, "apply_one", recording)
    return indexes


def _described(doc_id: str) -> str:
    return f"id: {doc_id}\nname: 旧\ndescription: 旧\n"


def _describe(doc_id: str, **values: str) -> UpdateOp:
    """呼び出しの前の値が「旧」の項目を書き換える操作。"""
    return UpdateOp(
        op="update",
        id=doc_id,
        expected_version=dict.fromkeys(values, value_hash("旧")),
        set=dict(values),
    )


def test_apply_operations_when_checks_deferred(
    make_session: Callable[[dict[str, str]], WriteSession],
    scripts: _Scripts,
    script_checker: DocumentChecker,
    applied_indexes: list[int],
) -> None:
    """違反が無ければ、操作の適用を 1 周で終える（正常系）。"""
    # 準備
    session = make_session({f"rules/{doc_id}.yaml": _described(doc_id) for doc_id in BATCH_IDS})
    operations: list[Operation] = [_describe(doc_id, name="新") for doc_id in BATCH_IDS]
    # 実行
    applied = apply_operations(session, script_checker, operations, {}, NOW)
    # 検証
    assert applied.failures == []
    assert applied_indexes == [0, 1, 2]
    assert [len(batch) for batch in scripts.batches] == [3]
    assert scripts.inline == []
    assert [[key.path for key in item.unchecked] for item in applied.results] == [["body"]] * 3


def test_apply_operations_when_deferred_violation(
    make_session: Callable[[dict[str, str]], WriteSession],
    scripts: _Scripts,
    script_checker: DocumentChecker,
) -> None:
    """違反した操作を取り消し、後の操作を取り消した状態に適用する（正常系）。"""
    # 準備
    session = make_session({"rules/a.yaml": _described("a"), "rules/b.yaml": _described("b")})
    operations: list[Operation] = [
        _describe("a", description="NG"),
        _describe("a", name="新"),
        _describe("b", name="新"),
        _describe("a", description="良"),
    ]
    # 実行
    applied = apply_operations(session, script_checker, operations, {}, NOW, atomic=False)
    # 検証
    statuses = {item.index: item.status for item in applied.results}
    assert statuses == {0: "failed", 1: "updated", 2: "updated", 3: "updated"}
    assert [len(batch) for batch in scripts.batches] == [3]
    assert len(scripts.inline) == 2
    assert all(body.startswith("id: a\n") and "NG" not in body for body in scripts.inline)
    data = session.docs["a"].data
    assert (data["name"], data["description"]) == ("新", "良")


@pytest.mark.parametrize("atomic", [True, False])
def test_apply_operations_when_deferred_violations_many(
    make_session: Callable[[dict[str, str]], WriteSession],
    scripts: _Scripts,
    script_checker: DocumentChecker,
    applied_indexes: list[int],
    atomic: bool,  # noqa: FBT001
) -> None:
    """違反の数によらず、操作の適用が 2 周で終わる（正常系）。"""
    # 準備
    ids = [f"d{number}" for number in range(10)]
    session = make_session({f"rules/{doc_id}.yaml": _described(doc_id) for doc_id in ids})
    violating = [_describe(doc_id, description="NG") for doc_id in ids[:5]]
    passing = [_describe(doc_id, description="良") for doc_id in ids[5:]]
    # 実行
    applied = apply_operations(
        session, script_checker, [*violating, *passing], {}, NOW, atomic=atomic
    )
    # 検証
    assert len(applied_indexes) == 20
    assert [index for index, _ in applied.failures] == [0, 1, 2, 3, 4]
    assert [len(batch) for batch in scripts.batches] == [10]
    assert scripts.inline == []


LISTS = "lists/index.yaml"
# `records` の要素を読み書きしうるモジュール
RECORD_MODULES = ("record_appends", "session", "document_check", "op_create")


class _NgChecker(FakeChecker):
    """名前が NG の要素に違反を返却する、ID の列を持たない種類の文書の検査の偽物。"""

    @override
    def _row_schema(self, _target: object, _kind: str) -> YamlObject:
        return {"type": "object", "properties": {"name": {}}}

    @override
    def check(self, _target: object, document: Document, **_kwargs: object) -> list[Violation]:
        return [Violation(path="name", rule="NG")] if document.data["name"] == "NG" else []


@pytest.fixture
def whole_file_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """既にある要素「既存」を含む内容の、読み込み（load）と書き出し（dump）を記録する並びを返却する。"""
    calls: list[str] = []

    def recording_load(text: str, *, file: str | None = None) -> CommentedMap:
        if "既存" in text:
            calls.append("load")
        return load_roundtrip(text, file=file)

    def recording_dump(doc: CommentedMap, *, original: str | None = None) -> str:
        dumped = dump_roundtrip(doc, original=original)
        if "既存" in dumped:
            calls.append("dump")
        return dumped

    for module in RECORD_MODULES:
        target = f"project_index.features.write.{module}"
        monkeypatch.setattr(f"{target}.load_roundtrip", recording_load, raising=False)
        monkeypatch.setattr(f"{target}.dump_roundtrip", recording_dump, raising=False)
    return calls


def _creates(*names: str) -> list[Operation]:
    return [CreateOp(op="create", kind="items", data={"name": name}) for name in names]


def _pending_names(session: WriteSession) -> list[object]:
    """書く予定の内容の配列の要素の名前。"""
    loaded = cast("dict[str, list[dict[str, object]]]", load_yaml(session.pending[LISTS] or ""))
    return [element["name"] for element in loaded["items"]]


@pytest.mark.parametrize("count", [pytest.param(3, id="3"), pytest.param(30, id="30")])
def test_apply_operations_when_records_created(
    make_session: Callable[..., WriteSession], whole_file_calls: list[str], count: int
) -> None:
    """同じ管理用の YAML への追加は、件数によらず全体の読み込みと書き出しが 1 回ずつになる（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - name: 既存\n  - name: 二\n"}, (ITEMS,))
    names = [f"n{number}" for number in range(count)]
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", _NgChecker()), _creates(*names), {}, NOW
    )
    # 検証
    assert applied.failures == []
    assert whole_file_calls == ["load", "dump"]
    assert _pending_names(session) == ["既存", "二", *names]


def test_apply_operations_when_records_not_atomic(
    make_session: Callable[..., WriteSession],
) -> None:
    """失敗した操作の要素を残さず、後の要素の番号を詰める（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - name: 既存\n"}, (ITEMS,))
    existing = f"{LISTS}#0"
    update = UpdateOp(
        op="update",
        id=existing,
        expected_version=session.docs[existing].version,
        set={"name": "更新"},
    )
    operations = [*_creates("一", "NG"), update, *_creates("三")]
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", _NgChecker()), operations, {}, NOW, atomic=False
    )
    # 検証
    assert [index for index, _ in applied.failures] == [1]
    assert _pending_names(session) == ["更新", "一", "三"]
    assert applied.ids == [f"{LISTS}#1", existing, f"{LISTS}#2"]


def test_apply_operations_when_records_failed_atomic(
    make_session: Callable[..., WriteSession], whole_file_calls: list[str]
) -> None:
    """`atomic` で失敗があれば、ファイル全体を書き出さない（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - name: 既存\n"}, (ITEMS,))
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", _NgChecker()), _creates("一", "NG", "三"), {}, NOW
    )
    # 検証
    assert [index for index, _ in applied.failures] == [1]
    assert whole_file_calls == ["load"]


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        pytest.param(["三"], ["既存", "一", "三"], id="create_after_failure"),
        pytest.param([], ["既存", "一"], id="failure_at_last"),
    ],
)
def test_apply_operations_when_records_update_failed(
    make_session: Callable[..., WriteSession], last: list[str], expected: list[str]
) -> None:
    """保持した要素をまとめた後の操作が失敗しても、追加した要素のみを残す（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - name: 既存\n"}, (ITEMS,))
    existing = f"{LISTS}#0"
    update = UpdateOp(
        op="update",
        id=existing,
        expected_version=session.docs[existing].version,
        set={"name": "NG"},
    )
    operations = [*_creates("一"), update, *_creates(*last)]
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", _NgChecker()), operations, {}, NOW, atomic=False
    )
    # 検証
    assert [index for index, _ in applied.failures] == [1]
    assert _pending_names(session) == expected


class _RenameChecker(FakeChecker):
    """まとめての検査が受け取った文書と改名前の ID を記録し、1 回目のみ `violating` の文書に違反を返却する偽物。"""

    def __init__(self, *violating: str) -> None:
        super().__init__()
        self.batches: list[tuple[list[str], object]] = []
        self._violating = violating

    @override
    def check_batch(
        self, _target: object, documents: list[Document], **kwargs: object
    ) -> list[list[Violation]]:
        self.batches.append(([document.id for document in documents], kwargs.get("renamed_ids")))
        violating = self._violating if len(self.batches) == 1 else ()
        return [
            [Violation(path="name", rule="batch: NG")] if document.id in violating else []
            for document in documents
        ]


def test_apply_operations_when_updated_and_renamed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """書き換えた後に改名した文書を、改名後の要素 1 件のみで検査する（正常系）。"""
    # 準備
    session = make_session({"rules/a.yaml": "id: a\nname: 旧\n"})
    checker = _RenameChecker()
    operations: list[Operation] = [
        UpdateOp(
            op="update",
            id="a",
            expected_version=session.docs["a"].version,
            set={"name": "新"},
        ),
        RenameOp(op="rename", id="a", new_id="b", expected_version={"id": value_hash("a")}),
    ]
    # 実行
    applied = apply_operations(
        session, cast("DocumentChecker", checker), operations, {}, NOW, atomic=True
    )
    # 検証
    assert applied.failures == []
    assert checker.batches == [(["b"], ["a"])]


def test_apply_operations_when_rename_not_atomic(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """除外した改名の ID を指定しない（正常系）。"""
    # 準備
    session = make_session({"rules/a.yaml": "id: a\nname: A\n", "rules/c.yaml": "id: c\nname: C\n"})
    checker = _RenameChecker("b")
    operations: list[Operation] = [
        RenameOp(op="rename", id="a", new_id="b", expected_version=session.docs["a"].version),
        RenameOp(op="rename", id="c", new_id="d", expected_version=session.docs["c"].version),
    ]
    # 実行
    apply_operations(session, cast("DocumentChecker", checker), operations, {}, NOW, atomic=False)
    # 検証
    assert checker.batches == [(["b", "d"], ["a", "c"]), (["d"], ["c"])]
