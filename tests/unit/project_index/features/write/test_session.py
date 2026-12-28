from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from project_index.features.seen.types import LastRead
from project_index.features.write import session as session_module
from project_index.features.write.session import (
    SPLIT_OR_RETRY_STEP,
    WriteSession,
    check_version,
)
from project_index.shared.deadline import Deadline
from project_index.shared.errors import (
    VersionMismatchError,
    WriteDeadlineExceededError,
)
from project_index.shared.files import replace_files
from project_index.shared.hashing import value_hash
from project_index.shared.yaml_io import load_yaml
from tests.unit.project_index.features.write.conftest import (
    ITEMS,
    RULES,
    append_element,
    expire_when,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import ServedSource


@pytest.fixture
def session(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> WriteSession:
    """文書を持たない配信元の作業状態を返却する。"""
    root = tmp_path / "sample"
    root.mkdir()

    def load(_target: object) -> SimpleNamespace:
        return SimpleNamespace(documents=[])

    def invalidate(_paths: list[Path]) -> None:
        """キャッシュを持たないため、何もしない。"""

    def register(_target: object, _paths: list[Path], *, wait_sec: float) -> None:
        """保存先を持たないため、何もしない。"""

    store = SimpleNamespace(load=load, invalidate=invalidate, register=register)
    target = make_target(make_served_source(root=root))
    return WriteSession(store=store, target=target)  # pyright: ignore[reportArgumentType]


def test_check_version_when_fields(make_document: Callable[..., Document]) -> None:
    """項目ごとのハッシュ（正常系）。"""
    # 準備
    document = make_document(data={"id": "doc-1", "name": "変えた名前", "description": "同じ"})
    expected = {"description": value_hash("同じ")}
    # 実行・検証
    check_version(document, expected, last_read=None)


def test_check_version_when_mismatch(make_document: Callable[..., Document]) -> None:
    """違うバージョン（異常系）。"""
    # 準備
    document = make_document(version="new123", body="id: doc-1\nname: 新しい\n")
    last_read = LastRead(
        doc_id="doc-1",
        version="old123",
        doc_kind="rules",
        content="id: doc-1\nname: 古い\n",
        read_at=datetime(2026, 10, 28, tzinfo=UTC),
    )
    # 実行・検証
    with pytest.raises(VersionMismatchError) as exc_info:
        check_version(document, "old123", last_read=last_read)
    assert exc_info.value.current == "new123"
    assert "- name: 古い" in exc_info.value.diff
    assert "+ name: 新しい" in exc_info.value.diff


def test_write_pending(session: WriteSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """本文のファイルを全て書き込んでから、管理用の YAML を書き込む（正常系）。"""
    # 準備
    base = session.target.base
    (base / "old.md").write_text("old\n", encoding="utf-8")
    session.bodies = {"new.md": "new\n", "old.md": None}
    session.pending = {"files.yaml": "files: []\n", "a.yaml": "id: a\n"}
    calls: list[dict[Path, str | None]] = []

    def recording(contents: Mapping[Path, str | None]) -> None:
        calls.append(dict(contents))
        replace_files(contents)

    monkeypatch.setattr(session_module, "replace_files", recording)
    # 実行
    result = session.write_pending()
    # 検証
    assert calls == [
        {base / "new.md": "new\n", base / "old.md": None},
        {base / "files.yaml": "files: []\n", base / "a.yaml": "id: a\n"},
    ]
    assert result == [base / "new.md", base / "old.md", base / "files.yaml", base / "a.yaml"]
    assert (base / "new.md").read_text(encoding="utf-8") == "new\n"
    assert not (base / "old.md").exists()
    assert (base / "files.yaml").read_text(encoding="utf-8") == "files: []\n"
    assert (base / "a.yaml").read_text(encoding="utf-8") == "id: a\n"


def test_write_pending_when_body_fails(
    session: WriteSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本文のファイルの書き込みに失敗したら、管理用の YAML を書き込まない（異常系）。"""
    # 準備
    index = session.target.base / "files.yaml"
    index.write_text("files: [old]\n", encoding="utf-8")
    session.bodies = {"new.md": "new\n"}
    session.pending = {"files.yaml": "files: []\n"}

    def failing(_contents: Mapping[Path, str | None]) -> None:
        msg = "replace failed"
        raise OSError(msg)

    monkeypatch.setattr(session_module, "replace_files", failing)
    # 実行・検証
    with pytest.raises(OSError, match="replace failed"):
        session.write_pending()
    assert index.read_text(encoding="utf-8") == "files: [old]\n"


def test_write_pending_when_registered(
    session: WriteSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """書き込んだ後に解析結果を登録する（正常系）。"""
    # 準備
    session.pending = {"a.yaml": "id: a\n"}
    session.deadline = Deadline(
        limit_sec=32, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=lambda: 31.8
    )
    calls: list[tuple[str, list[Path]]] = []
    waits: list[float] = []

    def invalidate(paths: list[Path]) -> None:
        calls.append(("invalidate", list(paths)))

    def register(_target: object, paths: list[Path], *, wait_sec: float) -> None:
        calls.append(("register", list(paths)))
        waits.append(wait_sec)

    monkeypatch.setattr(session.store, "invalidate", invalidate)
    monkeypatch.setattr(session.store, "register", register)
    # 実行
    session.write_pending()
    # 検証
    path = session.target.base / "a.yaml"
    assert calls == [("invalidate", [path]), ("register", [path])]
    assert waits == [pytest.approx(0.2)]


A_AND_B = {"rules/a.yaml": "id: a\nname: A\n", "rules/b.yaml": "id: b\nname: B\n"}


def test_commit(
    make_session: Callable[[dict[str, str]], WriteSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """渡した文書に差し替え、文書を作り直さない（正常系）。"""
    # 準備
    session = make_session(A_AND_B)
    text = "id: a\nname: A2\n"
    documents = session.build("rules/a.yaml", text, RULES)
    calls: list[object] = []

    def recording(_self: WriteSession, *args: object) -> list[Document]:
        calls.append(args)
        return []

    monkeypatch.setattr(WriteSession, "build", recording)
    # 実行
    session.commit("rules/a.yaml", text, RULES, documents)
    # 検証
    assert list(session.docs) == ["b", "a"]
    assert session.docs["a"] is documents[0]
    assert session.pending == {"rules/a.yaml": text}
    assert calls == []


def test_commit_when_deleted(make_session: Callable[[dict[str, str]], WriteSession]) -> None:
    """消すファイルの文書だけを除く（正常系）。"""
    # 準備
    session = make_session(A_AND_B)
    # 実行
    session.commit("rules/a.yaml", None, RULES)
    # 検証
    assert list(session.docs) == ["b"]
    assert session.pending == {"rules/a.yaml": None}


def test_commit_when_restored(make_session: Callable[[dict[str, str]], WriteSession]) -> None:
    """戻した後の記録は、戻した文書を差し替える（正常系）。"""
    # 準備
    session = make_session({"rules/a.yaml": "id: a\nname: A\n"})
    snapshot = session.snapshot()
    session.commit("rules/a.yaml", "id: x\nname: X\n", RULES)
    session.restore(snapshot)
    # 実行
    session.commit("rules/a.yaml", "id: y\nname: Y\n", RULES)
    # 検証
    assert list(session.docs) == ["y"]


def test_commit_when_id_changes(make_session: Callable[[dict[str, str]], WriteSession]) -> None:
    """作業状態を作成した直後の記録で、ID が変わる文書に差し替える（正常系）。"""
    # 準備
    session = make_session({"rules/a.yaml": "id: a\nname: A\n"})
    # 実行
    session.commit("rules/a.yaml", "id: c\nname: C\n", RULES)
    # 検証
    assert list(session.docs) == ["c"]


def test_check_deadline(make_session: Callable[[dict[str, str]], WriteSession]) -> None:
    """期限の前と、期限を持たない作業状態では送出しない（正常系）。"""
    # 準備
    without_deadline = make_session(A_AND_B)
    before_deadline = make_session(A_AND_B)
    expire_when(before_deadline, lambda: False)
    # 実行・検証
    without_deadline.check_deadline()
    before_deadline.check_deadline()


def test_check_deadline_when_passed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """期限を過ぎている（異常系）。"""
    # 準備
    session = make_session(A_AND_B)
    expire_when(session, lambda: True)
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限") as exc_info:
        session.check_deadline()
    assert exc_info.value.next_steps == [SPLIT_OR_RETRY_STEP]


def test_restore_when_twice(make_session: Callable[[dict[str, str]], WriteSession]) -> None:
    """同じ控えへ 2 回戻しても、控えの内容になる（正常系）。"""
    # 準備
    session = make_session(A_AND_B)
    snapshot = session.snapshot()
    session.commit("rules/a.yaml", "id: x\nname: X\n", RULES)
    session.restore(snapshot)
    session.commit("rules/b.yaml", "id: y\nname: Y\n", RULES)
    session.bodies["files/f1.md"] = "1\n"
    # 実行
    session.restore(snapshot)
    # 検証
    assert list(session.docs) == ["a", "b"]
    assert session.pending == {}
    assert session.bodies == {}


LISTS = "lists/index.yaml"


def test_restore_when_appended(make_session: Callable[..., WriteSession]) -> None:
    """控えの後に追加した要素のみを取り消す（正常系）。"""
    # 準備
    session = make_session({LISTS: "items: []\n"}, (ITEMS,))
    append_element(session, ITEMS, LISTS, {"id": "a", "name": "A"})
    snapshot = session.snapshot()
    append_element(session, ITEMS, LISTS, {"id": "b", "name": "B"})
    # 実行
    session.restore(snapshot)
    # 検証
    assert list(session.docs) == ["a"]
    assert load_yaml(session.text(LISTS)) == {"items": [{"id": "a", "name": "A"}]}


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {LISTS: "items:\n  - id: a\n    name: A\n"},
            "items:\n  - id: a\n    name: A\n  - id: b\n    name: B\n",
            id="existing_file",
        ),
        pytest.param({}, "items:\n  - id: b\n    name: B\n", id="missing_file"),
    ],
)
def test_text_when_appended(
    make_session: Callable[..., WriteSession], files: dict[str, str], expected: str
) -> None:
    """保持した要素を含む内容を返却する（正常系）。"""
    # 準備
    session = make_session(files, (ITEMS,))
    append_element(session, ITEMS, LISTS, {"id": "b", "name": "B"})
    # 実行
    exists = session.exists(LISTS)
    text = session.text(LISTS)
    # 検証
    assert exists is True
    assert text == expected
    assert session.pending == {LISTS: expected}
    assert session.appends.has(LISTS) is False
