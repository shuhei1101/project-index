from datetime import datetime
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents import parse_build as parse_build_module
from project_index.features.documents.parse_build import (
    build_documents,
    lacks_body_file,
    parse_text,
    resolve_body_path,
    version_of,
    with_dates,
)
from project_index.features.documents.parsed import ParsedBody, ParsedFileKey
from project_index.features.history.types import FileDates
from project_index.shared.hashing import blob_sha, content_hash, value_hash
from tests.unit.project_index.features.documents.conftest import ITEMS, NOTES, RULES

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.parsed import (
        ParsedDocument,
        ParsedDocumentKey,
        ParsedFile,
    )
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject


def _no_body(_path: str) -> ParsedBody | None:
    """本文のファイルが 1 つも無い `body_of`。"""
    return None


def _body(text: str) -> ParsedBody:
    """本文を作る。"""
    return ParsedBody(sha=blob_sha(text.encode("utf-8")), text=text)


def test_parse_text_when_element_reused(
    make_parsed: Callable[..., ParsedFile], monkeypatch: pytest.MonkeyPatch
) -> None:
    """既にある要素は作り直さない（正常系）。"""
    # 準備
    text = "items:\n- id: a\n- id: b\n"
    known = make_parsed("items:\n- id: a\n", ITEMS, path="items.yaml").entries[0].document
    calls: list[object] = []
    real = parse_build_module.resolve_metadata

    def recording(data: YamlObject, table: DocumentTable) -> YamlObject:
        calls.append(data)
        return real(data, table)

    monkeypatch.setattr(parse_build_module, "resolve_metadata", recording)
    key = ParsedFileKey(source_id="sample", path="items.yaml", content_sha="s", table_hash="items")
    values: dict[ParsedDocumentKey, ParsedDocument] = {known.key: known}
    # 実行
    result = parse_text(text, key, ITEMS, reuse=lambda _keys: values)
    # 検証
    assert result.entries[0].document is known
    assert [entry.document.data["id"] for entry in result.entries] == ["a", "b"]
    assert len(calls) == 1


def test_parse_text_when_not_mapping_element(make_parsed: Callable[..., ParsedFile]) -> None:
    """辞書でない要素（正常系）。"""
    # 実行
    result = make_parsed("items: [{id: a}, 3, {id: b}]\n", ITEMS, path="items.yaml")
    # 検証
    assert [entry.index for entry in result.entries] == [0, 2]
    assert [problem.reason for problem in result.problems] == ["not_mapping"]
    assert "items[1]" in result.problems[0].detail


def test_parse_text_when_yaml11_ambiguous_string(make_parsed: Callable[..., ParsedFile]) -> None:
    """本文のファイルを持たない要素の本文で、YAML 1.1 で数になる文字列に引用符を付ける（正常系）。"""
    # 実行
    result = make_parsed("items:\n- id: a\n  at: 7:02\n", ITEMS, path="items.yaml")
    # 検証
    body = result.entries[0].document.own_body
    assert body is not None
    assert body.text == "id: a\nat: '7:02'\n"


def test_build_documents_when_index_moved(make_parsed: Callable[..., ParsedFile]) -> None:
    """番号が変わった要素の ID と名前（正常系）。"""
    # 準備
    before = make_parsed("items:\n- x: 1\n", ITEMS, path="items.yaml")
    known = before.entries[0].document
    values = {known.key: known}
    key = ParsedFileKey(source_id="sample", path="items.yaml", content_sha="s", table_hash="items")
    after = parse_text("items:\n- x: 0\n- x: 1\n", key, ITEMS, reuse=lambda _keys: values)
    # 実行
    documents, problems = build_documents(after, ITEMS, _no_body)
    # 検証
    assert problems == []
    assert after.entries[1].document is known
    assert documents[1].id == "items.yaml#1"
    assert documents[1].metadata["name"] == "items.yaml#1"


def test_build_documents_when_problems_mixed(make_parsed: Callable[..., ParsedFile]) -> None:
    """理由の並び（正常系）。"""
    # 準備
    file = make_parsed(
        "files: [{path: none.md}, 3, {path: none2.md}]\n", NOTES, path="notes/files.yaml"
    )
    # 実行
    documents, problems = build_documents(file, NOTES, _no_body)
    # 検証
    assert documents == []
    assert [problem.reason for problem in problems] == [
        "missing_body_file",
        "not_mapping",
        "missing_body_file",
    ]


def test_build_documents_when_shared(make_parsed: Callable[..., ParsedFile]) -> None:
    """文書の値を書き換えない（正常系）。"""
    # 準備
    file = make_parsed("id: a\n")
    # 実行
    first, _ = build_documents(file, RULES, _no_body)
    second, _ = build_documents(file, RULES, _no_body)
    # 検証
    assert first[0].metadata == second[0].metadata
    assert first[0].metadata["name"] == "a"
    assert "name" not in file.entries[0].document.metadata


@pytest.mark.parametrize(
    ("text", "table", "body", "expected"),
    [
        pytest.param("id: a\n", RULES, "id: a\n", content_hash("id: a\n"), id="file"),
        pytest.param(
            "files:\n- path: x.md\n",
            NOTES,
            "本文\n",
            value_hash([{"path": "x.md"}, "本文\n"]),
            id="body_file",
        ),
        pytest.param("items:\n- x: 1\n", ITEMS, "x: 1\n", value_hash({"x": 1}), id="element"),
    ],
)
def test_version_of(
    make_parsed: Callable[..., ParsedFile],
    text: str,
    table: DocumentTable,
    body: str,
    expected: str,
) -> None:
    """文書の種類ごとの計算（正常系）。"""
    # 準備
    document = make_parsed(text, table, path="notes/files.yaml").entries[0].document
    parsed_body = _body(body)
    # 実行
    result = version_of(document, parsed_body)
    # 検証
    assert result == expected
    assert document.versions == {parsed_body.sha: expected}


def test_version_of_when_saved(make_parsed: Callable[..., ParsedFile]) -> None:
    """保存した値を求め直さない（正常系）。"""
    # 準備
    document = make_parsed("id: a\n").entries[0].document
    body = _body("id: a\n")
    document.versions[body.sha] = "saved"
    # 実行
    result = version_of(document, body)
    # 検証
    assert result == "saved"


def test_with_dates_when_untracked_again(make_document: Callable[..., Document]) -> None:
    """Git の日時が無くなったら内容の日時に戻す（正常系）。"""
    # 準備
    moment = datetime.fromisoformat("2026-05-01T00:00:00+09:00")
    document = make_document(data={"id": "a", "updated": "2026-01-02T00:00:00+09:00"})
    dated = with_dates(document, {document.path: FileDates(created=moment, updated=moment)})
    # 実行
    result = with_dates(dated, {})
    # 検証
    assert dated.updated == moment
    assert result.created is None
    assert result.updated == datetime.fromisoformat("2026-01-02T00:00:00+09:00")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param({}, True, id="no_column"),
        pytest.param({"path": None}, True, id="null"),
        pytest.param({"path": ""}, True, id="empty"),
        pytest.param({"path": "a.md"}, False, id="value"),
        pytest.param({"path": 3}, False, id="not_string"),
    ],
)
def test_lacks_body_file(data: object, *, expected: bool) -> None:
    """列の有無と値（正常系）。"""
    # 準備
    column = "path"
    # 実行
    result = lacks_body_file(cast("YamlObject", data), column)
    # 検証
    assert result is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("n1.md", "notes/n1.md", id="same_folder"),
        pytest.param("../../outside/n3.md", None, id="outside_source"),
        pytest.param("../a.md", "a.md", id="parent_folder"),
        pytest.param("", None, id="empty"),
        pytest.param(1, None, id="not_string"),
    ],
)
def test_resolve_body_path(value: object, expected: str | None) -> None:
    """管理用の YAML のフォルダから解く（正常系）。"""
    # 準備
    path = "notes/index.yaml"
    # 実行
    result = resolve_body_path(path, value)
    # 検証
    assert result == expected
