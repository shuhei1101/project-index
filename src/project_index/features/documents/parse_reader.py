"""保持している解析結果・保存した解析結果・ファイルの解析の順の読み込みと、読み込みの記録。"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from itertools import batched
from typing import TYPE_CHECKING, Literal
from weakref import WeakValueDictionary

from project_index.features.documents.file_contents import FileContents, decode_text
from project_index.features.documents.parse_build import build_documents, parse_text
from project_index.features.documents.parsed import (
    LoadCounts,
    ParsedBody,
    ParsedDocument,
    ParsedDocumentKey,
    ParsedEntry,
    ParsedFile,
    ParsedFileKey,
    share_content,
)
from project_index.features.documents.types import Document, LoadProblem
from project_index.features.sources.types import DocumentTable
from project_index.shared.hashing import blob_sha

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from project_index.features.documents.parse_database import WaitBudget
    from project_index.features.documents.parse_store import ParseStore, StoredFile
    from project_index.features.documents.parsed import RowRef, Table
    from project_index.shared.background import BackgroundGate

logger = logging.getLogger(__name__)

# 保存先からの取得と保存をまとめるファイルの数
READ_BATCH = 200
# 読み込みと登録が、保存先のロックを待つ秒数の合計
LOAD_WAIT_SEC = 0.5

# 値か本文の取得元。大きいほうを文書の取得元に数える
_STORED = 1
_PARSED = 2


@dataclass(frozen=True, slots=True)
class ReadItem:
    """読み込むファイルと、該当した文書の行。"""

    # 配信元の直下からのパス
    path: str
    table: DocumentTable
    table_hash: str


@dataclass(frozen=True, slots=True)
class ReadFile:
    """1 つのファイルの解析結果と、組み立てた文書。"""

    # 保持する側がこの参照を持つ間、次の読み込みで使用される
    parsed: ParsedFile
    # 日時を付けていない文書
    documents: list[Document]
    problems: list[LoadProblem]


@dataclass(slots=True)
class _Batch:
    """1 回にまとめて読み込む間に集める、解析結果と取得元。"""

    contents: FileContents
    # ファイルの番号 → 解析結果
    files: dict[int, ParsedFile] = field(default_factory=dict[int, ParsedFile])
    # 読めないため保存しないファイルの番号
    unsaved: set[int] = field(default_factory=set[int])
    # 本文のファイルのパス → 本文
    bodies: dict[str, ParsedBody] = field(default_factory=dict[str, ParsedBody])
    # id(文書の値か本文) → 取得元（保持していたものは無い）
    sources: dict[int, int] = field(default_factory=dict[int, int])
    # 保持していない間に `sources` の id が再利用されないように持つ、取得した文書の値と本文
    held: list[ParsedDocument | ParsedBody] = field(
        default_factory=list["ParsedDocument | ParsedBody"]
    )

    def mark(self, value: ParsedDocument | ParsedBody, source: int) -> None:
        """文書の値か本文の取得元を記録する。"""
        self.sources[id(value)] = source
        self.held.append(value)

    def fail(self, index: int, key: ParsedFileKey, error: OSError) -> None:
        """読めないファイルを、保存しない解析結果にする。"""
        self.files[index] = _unreadable(key, error)
        self.unsaved.add(index)


class ParseReader:
    """解析結果をプロセスの中で 1 つずつ共有し、無いもののみを保存先とファイルから読み込む。"""

    def __init__(self, store: ParseStore, gate: BackgroundGate) -> None:
        self.store = store
        self.gate = gate
        # どこかのキャッシュか文書が保持している、ファイル・文書の値・本文
        self._files = WeakValueDictionary[ParsedFileKey, ParsedFile]()
        self._documents = WeakValueDictionary[ParsedDocumentKey, ParsedDocument]()
        self._bodies = WeakValueDictionary[str, ParsedBody]()
        # （配信元の ID, パス, 要素のハッシュ）→ 行の定義によらず、内容が同じ文書の値
        self._contents = WeakValueDictionary[tuple[str, str, str], ParsedDocument]()
        # 4 つの辞書の読み書きを守る（取得と解析はロックの外で行う）
        self._lock = threading.Lock()

    def read(
        self,
        items: Sequence[ReadItem],
        contents: FileContents,
        *,
        source_id: str,
        wait: WaitBudget,
        defer: bool = True,
    ) -> tuple[list[ReadFile], LoadCounts]:
        """ファイルの並びを読み込み、文書と、取得元ごとの件数を返却する。"""
        found: list[ReadFile] = []
        counts = LoadCounts()
        for chunk in batched(items, READ_BATCH, strict=False):
            batch = _Batch(contents)
            self._load_files(batch, chunk, source_id)
            self._load_bodies(batch)
            for index, item in enumerate(chunk):
                parsed = batch.files[index]
                documents, problems = build_documents(parsed, item.table, batch.bodies.get)
                _count(counts, documents, batch.sources)
                found.append(ReadFile(parsed, documents, problems))
            self._save(batch, wait, defer=defer)
        return found, counts

    def live_rows(self) -> dict[Table, set[RowRef]]:
        """保持している解析結果の、今の世代に保存した行を返却する。"""
        generation = self.store.database.generation
        with self._lock:
            values: dict[Table, list[RowRef | None]] = {
                "parsed_files": [item.row for item in self._files.values()],
                "parsed_documents": [item.row for item in self._documents.values()],
                "parsed_bodies": [item.row for item in self._bodies.values()],
            }
        return {
            table: {row for row in rows if row is not None and row.generation == generation}
            for table, rows in values.items()
        }

    def _load_files(self, batch: _Batch, items: Sequence[ReadItem], source_id: str) -> None:
        """ファイルの解析結果を、保持・保存・解析の順に集める。"""
        keys: dict[int, ParsedFileKey] = {}
        with self.gate.unit():
            for index, item in enumerate(items):
                key = _file_key(item, source_id, "")
                try:
                    key = _file_key(item, source_id, batch.contents.sha(item.path))
                except OSError as error:
                    batch.fail(index, key, error)
                    continue
                keys[index] = key
            known = self._known_files(batch, list(keys.values()))
        for index in keys:
            parsed = known.get(keys[index])
            if parsed is not None:
                batch.files[index] = parsed
        # 残りのファイルの 1 件ごとの解析を、裏の処理の 1 件にする
        for index in self.gate.each([index for index in keys if index not in batch.files]):
            self._parse(batch, index, items[index], source_id)

    def _known_files(
        self, batch: _Batch, keys: Sequence[ParsedFileKey]
    ) -> dict[ParsedFileKey, ParsedFile]:
        """保持しているか保存した、ファイルの解析結果を返却する。"""
        with self._lock:
            known = {key: file for key in keys if (file := self._files.get(key)) is not None}
        stored = self.store.find_files([key for key in keys if key not in known])
        documents = self._known_documents(
            batch,
            [
                _document_key(key, element_hash)
                for key, file in stored.items()
                for _, element_hash in file.entries
            ],
        )
        for key, file in stored.items():
            entries = _resolve_entries(key, file, documents)
            # 指す先が 1 件でも無いファイルは、解析し直す
            if entries is not None:
                known[key] = self._share_file(ParsedFile(key, entries, file.problems, file.row))
        return known

    def _known_documents(
        self, batch: _Batch, keys: Iterable[ParsedDocumentKey]
    ) -> dict[ParsedDocumentKey, ParsedDocument]:
        """保持しているか保存した文書の値のうち、自身の本文が揃うものを返却する。"""
        unique = list(dict.fromkeys(keys))
        with self._lock:
            known = {key: value for key in unique if (value := self._documents.get(key))}
        stored = self.store.find_documents([key for key in unique if key not in known])
        shas = [item.own_body_sha for item in stored.values() if item.own_body_sha is not None]
        bodies = self._known_bodies(batch, shas)
        for key, item in stored.items():
            own_body = None if item.own_body_sha is None else bodies.get(item.own_body_sha)
            # 自身の本文のみが削除されている: 無い文書とする
            if item.own_body_sha is not None and own_body is None:
                continue
            document = self._share_document(
                ParsedDocument(
                    key=key,
                    data=item.data,
                    metadata=item.metadata,
                    body_path=item.body_path,
                    own_body=own_body,
                    versions=item.versions,
                    saved_versions=set(item.versions),
                    row=item.row,
                )
            )
            batch.mark(document, _STORED)
            known[key] = document
        return known

    def _known_bodies(self, batch: _Batch, shas: Iterable[str]) -> dict[str, ParsedBody]:
        """保持しているか保存した本文を返却する。"""
        unique = list(dict.fromkeys(shas))
        with self._lock:
            known = {sha: body for sha in unique if (body := self._bodies.get(sha)) is not None}
        for sha, body in self.store.find_bodies([s for s in unique if s not in known]).items():
            known[sha] = self._share_body(body)
            batch.mark(known[sha], _STORED)
        return known

    def _parse(self, batch: _Batch, index: int, item: ReadItem, source_id: str) -> None:
        """1 つのファイルを読んで解析し、既にある要素は使い回す。"""
        try:
            data = batch.contents.read(item.path)
        except OSError as error:
            batch.fail(index, _file_key(item, source_id, ""), error)
            return
        # SHA を求めた後に書き換えられた内容を、前の SHA で保存しない
        key = _file_key(item, source_id, blob_sha(data))
        reused: set[int] = set()

        def reuse(document_key: ParsedDocumentKey) -> ParsedDocument | None:
            document = self._known_documents(batch, [document_key]).get(document_key)
            if document is not None:
                reused.add(id(document))
            return document

        try:
            text = decode_text(data)
        except UnicodeDecodeError as error:
            batch.files[index] = self._share_file(_unreadable(key, error))
            return
        parsed = parse_text(text, key, item.table, reuse=reuse)
        entries: list[ParsedEntry] = []
        for entry in parsed.entries:
            document = entry.document
            if id(document) not in reused:
                if document.own_body is not None:
                    document.own_body = self._share_body(document.own_body)
                document = self._share_document(document)
                batch.mark(document, _PARSED)
            entries.append(ParsedEntry(entry.index, document))
        batch.files[index] = self._share_file(ParsedFile(key, tuple(entries), parsed.problems))

    def _load_bodies(self, batch: _Batch) -> None:
        """文書が指す本文のファイルの本文を、保持・保存・ファイルの順に集める。"""
        paths = sorted({path for file in batch.files.values() for path in file.body_paths()})
        shas: dict[str, str] = {}
        for path in self.gate.each(paths):
            sha = batch.contents.body_sha(path)
            # 無い・配信元の外を指すファイルは、文書にできない理由になる
            if sha is not None:
                shas[path] = sha
        with self.gate.unit():
            known = self._known_bodies(batch, shas.values())
        for path in self.gate.each(shas):
            body = known.get(shas[path])
            if body is None:
                data = batch.contents.read_body(path)
                if data is None:
                    continue
                body = self._share_body(_body_of(data))
                known[body.sha] = body
                batch.mark(body, _PARSED)
            batch.bodies[path] = body

    def _save(self, batch: _Batch, wait: WaitBudget, *, defer: bool) -> None:
        """読み込んだ解析結果を保存する（保存済みのものは保存先が除く）。"""
        files = [file for index, file in batch.files.items() if index not in batch.unsaved]
        bodies = list(batch.bodies.values())
        with self.gate.unit():
            result = self.store.save(files, bodies, wait, defer=defer)
        # 後から保存しない呼び出しは、登録しなかったことを残す
        if result == "timeout" and not defer:
            self.store.database.warn(TimeoutError("保存先のロックを取得できませんでした"))

    def _share_file(self, file: ParsedFile) -> ParsedFile:
        """保持しているファイルに加え、同じ鍵のものを先に保持していればそれを返却する。"""
        with self._lock:
            return self._files.setdefault(file.key, file)

    def _share_document(self, document: ParsedDocument) -> ParsedDocument:
        """保持している文書の値に加え、同じ鍵のものを先に保持していればそれを返却する。"""
        key = document.key
        with self._lock:
            if (held := self._documents.get(key)) is not None:
                return held
            content = (key.source_id, key.path, key.element_hash)
            share_content(document, self._contents.setdefault(content, document))
            self._documents[key] = document
            return document

    def _share_body(self, body: ParsedBody) -> ParsedBody:
        """保持している本文に加え、同じ内容のものを先に保持していればそれを返却する。"""
        with self._lock:
            return self._bodies.setdefault(body.sha, body)


def log_load(
    place: Literal["worktree", "folder", "revision"],
    source_id: str,
    path: str,
    counts: LoadCounts,
    seconds: float,
    *,
    first: bool,
) -> None:
    """読み込みの 1 回を、件数と一緒にログに残す（2 回目以降で新たに読み込んだ文書が無ければ残さない）。"""
    if not first and not counts.total():
        return
    logger.info(
        "文書を読み込んだ（place=%s source=%s path=%s parsed=%d stored=%d shared=%d sec=%.1f）",
        place,
        source_id,
        path,
        counts.parsed,
        counts.stored,
        counts.shared,
        seconds,
    )


def _file_key(item: ReadItem, source_id: str, sha: str) -> ParsedFileKey:
    """ファイルの解析結果の鍵を作る。"""
    return ParsedFileKey(
        source_id=source_id, path=item.path, content_sha=sha, table_hash=item.table_hash
    )


def _document_key(key: ParsedFileKey, element_hash: str) -> ParsedDocumentKey:
    """ファイルが指す文書の値の鍵を作る。"""
    return ParsedDocumentKey(
        source_id=key.source_id,
        path=key.path,
        table_hash=key.table_hash,
        element_hash=element_hash,
    )


def _resolve_entries(
    key: ParsedFileKey, file: StoredFile, documents: dict[ParsedDocumentKey, ParsedDocument]
) -> tuple[ParsedEntry, ...] | None:
    """保存した文書の並びを文書の値に解決する（1 件でも無ければ `None`）。"""
    entries: list[ParsedEntry] = []
    for index, element_hash in file.entries:
        document = documents.get(_document_key(key, element_hash))
        if document is None:
            return None
        entries.append(ParsedEntry(index, document))
    return tuple(entries)


def _unreadable(key: ParsedFileKey, error: Exception) -> ParsedFile:
    """`unreadable` の理由のみを持つ解析結果を作る。"""
    return ParsedFile(key, (), (LoadProblem(key.path, "unreadable", str(error)),))


def _body_of(data: bytes) -> ParsedBody:
    """本文のファイルの内容から本文を作る（UTF-8 で読めなければ `text` が `None`）。"""
    try:
        text = decode_text(data)
    except UnicodeDecodeError:
        text = None
    return ParsedBody(blob_sha(data), text)


def _count(counts: LoadCounts, documents: Sequence[Document], sources: dict[int, int]) -> None:
    """文書ごとに、値と本文の取得元のうち大きいほうを数える。"""
    for document in documents:
        if (origin := document.origin) is None:
            continue
        source = max(sources.get(id(origin.document), 0), sources.get(id(origin.body), 0))
        counts.parsed += source == _PARSED
        counts.stored += source == _STORED
        counts.shared += source == 0
