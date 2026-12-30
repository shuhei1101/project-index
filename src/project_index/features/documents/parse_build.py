"""ファイルの内容からの解析結果の作成と、解析結果からの文書の組み立て。"""

import dataclasses
import itertools
import posixpath
from datetime import date, datetime, time
from typing import TYPE_CHECKING, cast

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.fields import resolve_metadata
from project_index.features.documents.parsed import (
    DocumentOrigin,
    ParsedBody,
    ParsedDocument,
    ParsedDocumentKey,
    ParsedEntry,
    ParsedFile,
)
from project_index.features.documents.types import Document, LoadProblem
from project_index.shared.hashing import blob_sha, content_hash, typed_hash, value_hash
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import YamlLoadError, dump_roundtrip, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from project_index.features.documents.parsed import ParsedFileKey
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlMapping, YamlObject


def _no_reuse(_keys: Sequence[ParsedDocumentKey]) -> Mapping[ParsedDocumentKey, ParsedDocument]:
    """既にある文書の値を使用しない。"""
    return {}


# 本文のファイルのパスの解決と判定は、`loader.py` にも配置できない（`loader.py` がこのファイルを import するため循環する）
def resolve_body_path(path: str, value: object) -> str | None:
    """`body_file` の列の値を管理用の YAML のフォルダから解き、配信元の直下からのパスを返す。"""
    if not isinstance(value, str) or not value:
        return None
    relative = posixpath.normpath(posixpath.join(posixpath.dirname(path), value))
    if relative == ".." or relative.startswith(("../", "/")):
        return None
    return relative


def lacks_body_file(data: YamlMapping, column: str) -> bool:
    """`body_file` の行の要素が、本文のファイルを持たない要素か（列が無いか値が `None`・空の文字列）。"""
    value = get_field(data, column)
    return value is None or value == ""


def parse_text(
    text: str,
    key: ParsedFileKey,
    table: DocumentTable,
    *,
    first_index: int = 0,
    reuse: Callable[
        [Sequence[ParsedDocumentKey]], Mapping[ParsedDocumentKey, ParsedDocument]
    ] = _no_reuse,
) -> ParsedFile:
    """1 つのファイルの内容を、文書の行に従ってファイルの解析結果にする。

    `records` の配列の一部のみを持つ内容では、最初の要素のファイル全体での番号を `first_index` に指定する。
    """
    try:
        loaded = load_yaml(text, file=key.path)
    except YamlLoadError as error:
        problem = LoadProblem(key.path, "unreadable", str(error), error.line, error.column)
        return ParsedFile(key, (), (problem,))
    if not is_dict(loaded):
        problem = LoadProblem(key.path, "not_mapping", "最上位が辞書ではありません")
        return ParsedFile(key, (), (problem,))
    # YAML から読んだ辞書のキーは文字列として扱う
    data = cast("YamlObject", loaded)
    if table.records is None:
        document = ParsedDocument(
            key=_document_key(key, key.content_sha),
            data=data,
            metadata=resolve_metadata(data, table),
            body_path=None,
            # 1 ファイル 1 文書の本文は、ファイルの内容
            own_body=ParsedBody(key.content_sha, text),
        )
        return ParsedFile(key, (ParsedEntry(None, document),), ())
    elements: list[tuple[int, YamlObject, ParsedDocumentKey]] = []
    problems: list[LoadProblem] = []
    records = get_field(data, table.records)
    for index, record in enumerate(records if is_list(records) else [], start=first_index):
        if not is_dict(record):
            detail = f"{table.records}[{index}] が辞書ではありません"
            problems.append(LoadProblem(key.path, "not_mapping", detail))
            continue
        element = cast("YamlObject", record)
        elements.append((index, element, _document_key(key, typed_hash(element))))
    # 保存先の読み取りを要素の数だけ繰り返さないように、全ての要素の鍵を 1 回で指定する
    known = reuse([element_key for _, _, element_key in elements])
    entries = tuple(
        ParsedEntry(index, known.get(element_key) or _parse_element(element, element_key, table))
        for index, element, element_key in elements
    )
    return ParsedFile(key, entries, tuple(problems))


def _document_key(key: ParsedFileKey, element_hash: str) -> ParsedDocumentKey:
    """ファイルの中の文書 1 件の鍵を作る。"""
    return ParsedDocumentKey(
        source_id=key.source_id,
        path=key.path,
        table_hash=key.table_hash,
        element_hash=element_hash,
    )


def _parse_element(
    data: YamlObject, key: ParsedDocumentKey, table: DocumentTable
) -> ParsedDocument:
    """`records` の要素 1 つの文書の値を作る。"""
    metadata = resolve_metadata(data, table)
    # 本文のファイルを指す要素: パスのみを持つ（配信元の外を指すなら `None`）
    if table.body_file is not None and not lacks_body_file(data, table.body_file):
        body_path = resolve_body_path(key.path, get_field(data, table.body_file))
        return ParsedDocument(key, data, metadata, body_path, None)
    # 本文のファイルを持たない要素: 要素を書き出した YAML を本文にする
    text = dump_roundtrip(data)  # pyright: ignore[reportArgumentType]
    body = ParsedBody(blob_sha(text.encode("utf-8", "surrogatepass")), text)
    return ParsedDocument(key, data, metadata, None, body)


def build_documents(
    file: ParsedFile, table: DocumentTable, body_of: Callable[[str], ParsedBody | None]
) -> tuple[list[Document], list[LoadProblem]]:
    """ファイルの解析結果と本文から、日時を付けない文書を作る。"""
    documents: list[Document] = []
    # 辞書でない要素の番号は、文書の並びに無い番号を先頭から順に割り当てる
    used = {entry.index for entry in file.entries}
    free = (index for index in itertools.count() if index not in used)
    problems = [(next(free), problem) for problem in file.problems]
    for entry in file.entries:
        parsed = entry.document
        body = parsed.own_body
        if parsed.body_path is not None:
            body = body_of(parsed.body_path)
        # 本文のファイルが無い・配信元の外を指す・UTF-8 で読めない: 文書にしない
        if body is None or body.text is None:
            problems.append((entry.index or 0, _missing_body(file, entry, table)))
            continue
        documents.append(_build_document(file, entry, table, body, body.text))
    problems.sort(key=lambda item: item[0])
    return documents, [problem for _, problem in problems]


def _missing_body(file: ParsedFile, entry: ParsedEntry, table: DocumentTable) -> LoadProblem:
    """本文のファイルが無い要素の理由を作る。"""
    column = table.body_file or ""
    value = get_field(entry.document.data, column) if column else None
    detail = (
        f"{table.records}[{entry.index}] の {column}（{value}）が指すファイルがありません"
        if column
        else "本文を UTF-8 で読めません"
    )
    return LoadProblem(file.key.path, "missing_body_file", detail)


def _build_document(
    file: ParsedFile, entry: ParsedEntry, table: DocumentTable, body: ParsedBody, text: str
) -> Document:
    """文書の値と本文から 1 件の文書を作る。"""
    parsed = entry.document
    path = file.key.path
    # 本文のファイルを持たない `records` の要素は、指すファイルが無いため番号で区別する
    is_element = entry.index is not None and parsed.body_path is None
    fallback_id = f"{path}#{entry.index}" if is_element else parsed.body_path or path
    metadata = parsed.metadata
    document_id = str(metadata["id"]) if metadata.get("id") is not None else fallback_id
    if not metadata.get("name"):
        stem = posixpath.splitext(posixpath.basename(parsed.body_path or path))[0]
        # 文書の値はほかの場所と共有するため、複製に名前を補う
        metadata = {**metadata, "name": document_id if is_element else stem}
    return Document(
        id=document_id,
        kind=table.id,
        source_id=file.key.source_id,
        path=path,
        record_index=entry.index,
        data=parsed.data,
        body=text,
        body_path=parsed.body_path,
        metadata=metadata,
        version=version_of(parsed, body),
        created=None,
        updated=None,
        origin=DocumentOrigin(parsed, body),
    )


def version_of(document: ParsedDocument, body: ParsedBody) -> str:
    """文書の値と本文の組のバージョンを返却する（求めた値は `document.versions` に加える）。"""
    saved = document.versions.get(body.sha)
    if saved is not None:
        return saved
    if document.body_path is not None:
        # 本文のファイルを持つ要素は、本文のみが変わってもバージョンが変わる
        version = value_hash([document.data, body.text])
    elif document.own_body is not None and document.own_body.sha == document.key.element_hash:
        # 1 ファイル 1 文書は、自身の本文と文書の値のハッシュが、どちらもファイルの内容の SHA
        version = content_hash(body.text or "")
    else:
        version = value_hash(document.data)
    document.versions[body.sha] = version
    return version


def with_dates(document: Document, dates: Mapping[str, FileDates]) -> Document:
    """Git の日時か内容の項目の日時を付けた文書を返却する（今の値と同じなら同じオブジェクト）。"""
    found = dates.get(document.body_path or document.path)
    created = _as_datetime(document.data.get("created")) if found is None else found.created
    updated = _as_datetime(document.data.get("updated")) if found is None else found.updated
    if (document.created, document.updated) == (created, updated):
        return document
    return dataclasses.replace(document, created=created, updated=updated)


def _as_datetime(value: object) -> datetime | None:
    """ISO 8601 の文字列・日時・日付を日時にする。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        # 日付だけの値は、その日の 0 時（端末のタイムゾーン）にする
        return datetime.combine(value, time.min).astimezone()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None
