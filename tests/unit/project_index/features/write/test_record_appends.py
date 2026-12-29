"""`records` の配列へ追加する要素の保持とまとめの単体テスト。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from ruamel.yaml.comments import CommentedMap

from project_index.features.write import record_appends as record_appends_module
from project_index.features.write.record_appends import (
    append_record,
    merge_all_record_appends,
    merge_record_appends,
    next_record_index,
)
from project_index.shared.errors import WriteDeadlineExceededError
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip
from tests.unit.project_index.features.write.conftest import ITEMS, TERMS, expire_when

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.types import DocumentTable
    from project_index.features.write.session import WriteSession

LISTS = "lists/index.yaml"
TWO_ITEMS = "items:\n  - id: a\n    name: A\n  - id: b\n    name: B\n"


def _append(
    session: WriteSession, doc_id: str, table: DocumentTable = ITEMS, *, path: str = LISTS
) -> int:
    """ID と名前を持つ要素 1 件を追加し、その要素の番号を返す。"""
    records = table.records or ""
    element = CommentedMap({"id": doc_id, "name": doc_id.upper()})
    index = next_record_index(session, path, records)
    text = dump_roundtrip(CommentedMap({records: [element]}))
    append_record(session, records, element, session.build(path, text, table, first_index=index)[0])
    return index


@pytest.fixture
def loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """追加先の内容の読み込みを記録する並びを返却する。"""
    calls: list[str] = []

    def recording(text: str, *, file: str | None = None) -> CommentedMap:
        calls.append(text)
        return load_roundtrip(text, file=file)

    monkeypatch.setattr(record_appends_module, "load_roundtrip", recording)
    return calls


@pytest.fixture
def dumps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """ファイル全体の書き出しを記録する並びを返却する。"""
    calls: list[str] = []

    def recording(doc: CommentedMap, *, original: str | None = None) -> str:
        dumped = dump_roundtrip(doc, original=original)
        calls.append(dumped)
        return dumped

    monkeypatch.setattr(record_appends_module, "dump_roundtrip", recording)
    return calls


def test_next_record_index(make_session: Callable[..., WriteSession], loads: list[str]) -> None:
    """読み込みは 1 回で、保持した要素を含めた番号を返却する（正常系）。"""
    # 準備
    session = make_session({LISTS: TWO_ITEMS}, (ITEMS,))
    # 実行
    result = [_append(session, "c"), _append(session, "d"), _append(session, "e")]
    # 検証
    assert result == [2, 3, 4]
    assert loads == [TWO_ITEMS]


def test_next_record_index_when_pending_changed(
    make_session: Callable[..., WriteSession],
) -> None:
    """書く予定の内容が変わった場合は、再度読み込む（正常系）。"""
    # 準備
    session = make_session({LISTS: TWO_ITEMS}, (ITEMS,))
    before = next_record_index(session, LISTS, "items")
    five_items = "items:\n  - id: a\n  - id: b\n  - id: c\n  - id: d\n  - id: e\n"
    session.commit(LISTS, five_items, ITEMS)
    # 実行
    result = next_record_index(session, LISTS, "items")
    # 検証
    assert before == 2
    assert result == 5


def test_next_record_index_when_restored(
    make_session: Callable[..., WriteSession], loads: list[str]
) -> None:
    """操作を取り消した後も、読み込みの結果を使用する（正常系）。"""
    # 準備
    session = make_session({LISTS: TWO_ITEMS}, (ITEMS,))
    snapshot = session.snapshot()
    _append(session, "c")
    session.restore(snapshot)
    # 実行
    result = next_record_index(session, LISTS, "items")
    # 検証
    assert result == 2
    assert loads == [TWO_ITEMS]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {LISTS: "items:\n  - id: a\n    name: A\n"},
            (
                "items:\n  - id: a\n    name: A\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"
            ),
            id="indented",
        ),
        pytest.param(
            {LISTS: "items:\n- id: a\n  name: A\n"},
            (
                "items:\n- id: a\n  name: A\n"
                "- id: b\n  name: B\n- id: c\n  name: C\n- id: d\n  name: D\n"
            ),
            id="not_indented",
        ),
        pytest.param(
            {LISTS: "# 先頭\nitems:\n  # 要素 a\n  - id: a  # ID\n    name: A\n"},
            (
                "# 先頭\nitems:\n  # 要素 a\n  - id: a  # ID\n    name: A\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"
            ),
            id="comments",
        ),
        pytest.param(
            {LISTS: "items:\n  - id: a\n    name: A\n    tags: [x, y]\n"},
            (
                "items:\n  - id: a\n    name: A\n    tags: [x, y]\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"
            ),
            id="flow_value",
        ),
        pytest.param(
            {LISTS: "items:\n  - id: a\n    name: A\nother: 1\n"},
            (
                "items:\n  - id: a\n    name: A\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"
                "other: 1\n"
            ),
            id="following_key",
        ),
        pytest.param(
            {LISTS: "items: []\n"},
            ("items:\n  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"),
            id="empty_array",
        ),
        pytest.param(
            {LISTS: "title: T\n"},
            (
                "title: T\n"
                "items:\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"
            ),
            id="without_key",
        ),
        pytest.param(
            {},
            ("items:\n  - id: b\n    name: B\n  - id: c\n    name: C\n  - id: d\n    name: D\n"),
            id="missing_file",
        ),
    ],
)
def test_merge_record_appends(
    make_session: Callable[..., WriteSession], files: dict[str, str], expected: str
) -> None:
    """1 件ずつ書き出した内容と同じになる（正常系）。"""
    # 準備
    session = make_session(files, (ITEMS,))
    _append(session, "b")
    _append(session, "c")
    _append(session, "d")
    # 実行
    merge_record_appends(session, LISTS)
    # 検証
    assert session.pending == {LISTS: expected}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "items:\n  - id: a\n    tags: [x, y]\n  # 末尾\n",
            (
                "items:\n  - id: a\n    tags: [x, y]\n"
                "  - id: b\n    name: B\n  - id: c\n    name: C\n  # 末尾\n"
            ),
            id="flow_value",
        ),
        pytest.param(
            "items: []\n# 末尾\n",
            "items:\n  - id: b\n    name: B\n  - id: c\n    name: C\n# 末尾\n",
            id="empty_array",
        ),
    ],
)
def test_merge_record_appends_when_comment_after_flow(
    make_session: Callable[..., WriteSession], text: str, expected: str
) -> None:
    """フロー形式の値の直後のコメントは、追加した要素の後ろに残る（正常系）。"""
    # 準備
    session = make_session({LISTS: text}, (ITEMS,))
    _append(session, "b")
    _append(session, "c")
    # 実行
    merge_record_appends(session, LISTS)
    # 検証
    assert session.pending == {LISTS: expected}


def test_merge_record_appends_when_two_kinds(
    make_session: Callable[..., WriteSession], dumps: list[str]
) -> None:
    """同じファイルの 2 つの配列への追加を、1 回の書き出しでまとめる（正常系）。"""
    # 準備
    session = make_session({LISTS: "items:\n  - id: a\nterms:\n  - id: t\n"}, (ITEMS, TERMS))
    _append(session, "b")
    _append(session, "u", TERMS)
    # 実行
    merge_record_appends(session, LISTS)
    # 検証
    expected = (
        "items:\n  - id: a\n  - id: b\n    name: B\nterms:\n  - id: t\n  - id: u\n    name: U\n"
    )
    assert session.pending == {LISTS: expected}
    assert dumps == [expected]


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
def test_merge_record_appends_when_restored(
    make_session: Callable[..., WriteSession], files: dict[str, str], expected: str
) -> None:
    """まとめた後に操作を取り消しても、追加先の内容を再度読み込んでまとめる（正常系）。"""
    # 準備
    session = make_session(files, (ITEMS,))
    _append(session, "b")
    snapshot = session.snapshot()
    session.text(LISTS)
    session.restore(snapshot)
    # 実行
    merge_record_appends(session, LISTS)
    # 検証
    assert session.pending == {LISTS: expected}


def test_merge_all_record_appends(make_session: Callable[..., WriteSession]) -> None:
    """要素を保持している全てのファイルをまとめる（正常系）。"""
    # 準備
    other = "lists/other.yaml"
    session = make_session({LISTS: "items: []\n", other: "items: []\n"}, (ITEMS,))
    _append(session, "b")
    _append(session, "c", path=other)
    # 実行
    merge_all_record_appends(session)
    # 検証
    assert session.pending == {
        LISTS: "items:\n  - id: b\n    name: B\n",
        other: "items:\n  - id: c\n    name: C\n",
    }


def test_merge_all_record_appends_when_deadline_passed(
    make_session: Callable[..., WriteSession],
) -> None:
    """期限を過ぎていれば、まとめずに止める（異常系）。"""
    # 準備
    session = make_session({LISTS: "items: []\n"}, (ITEMS,))
    _append(session, "b")
    expire_when(session, lambda: True)
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        merge_all_record_appends(session)
    assert session.pending == {}
