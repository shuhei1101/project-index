"""`rename` の操作で、改名した文書を参照する文書の参照の書き換え。"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.documents.types import Document
from project_index.features.sources.types import (
    DocumentTable,
)
from project_index.features.write.references import (
    rewrite_references,
)
from project_index.features.write.types import (
    ReferenceChange,
    WriteResultItem,
)
from project_index.shared.yaml_io import (
    dump_roundtrip,
    load_roundtrip,
)

if TYPE_CHECKING:
    from datetime import datetime

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.rename_plan import RenamePlan
    from project_index.features.write.session import WriteSession

from project_index.features.write.document_check import check_and_commit
from project_index.features.write.record_appends import records_of
from project_index.features.write.rename_plan import mentions, rename_needles, rewritten_body
from project_index.features.write.session import (
    content_for,
    document_diff,
    finish_write,
    skip_columns,
    stamp_dates,
    writable_table,
    writes_dates,
)

ChangedDocument = tuple[Document, DocumentTable, list[ReferenceChange], dict[str, str]]


@dataclass
class _RecordsFile:
    """`records` の行のファイル 1 つの、往復編集の読み込みの結果と書き換えた要素。"""

    text: str
    container: CommentedMap
    # 書き換えた要素の文書と、書き換えた箇所・本文
    changed: list[ChangedDocument] = field(default_factory=list[ChangedDocument])


@dataclass
class _ReferrerScan:
    """改名 1 件の参照元の書き換えで、ファイルごとに 1 回だけ読み込んだ結果。"""

    needles: list[str]
    # パス → ファイルの文字列（書く予定の内容があればそれ）
    texts: dict[str, str] = field(default_factory=dict[str, str])
    # records の行のファイルのパス → 往復編集の読み込みの結果と書き換えた要素
    records: dict[str, _RecordsFile] = field(default_factory=dict[str, _RecordsFile])
    # 同じ操作で扱った本文のファイル
    seen: set[str] = field(default_factory=set[str])

    def text(self, session: WriteSession, path: str) -> str:
        """ファイルの文字列を 1 回だけ読む。"""
        if path not in self.texts:
            self.texts[path] = session.text(path)
        return self.texts[path]

    def is_candidate(self, session: WriteSession, document: Document) -> bool:
        """ファイルの文字列か `.md` の本文が、改名前の ID・ファイル名を含むか。"""
        if mentions(self.text(session, document.path), self.needles):
            return True
        path = document.body_path
        return (
            path is not None
            and path.endswith(".md")
            and mentions(session.read_body(path), self.needles)
        )


def rewrite_referrers(
    session: WriteSession,
    checker: DocumentChecker,
    plan: RenamePlan,
    index: int,
    now: datetime,
) -> list[tuple[WriteResultItem, DocumentTable]]:
    """同じ配信元のほかの文書の、改名前の ID・パスを指す箇所を書き換える。

    SQLite の表の行の文書は読み取り専用のため、ファイルを読み込まず、書き換えない。
    ファイルの文字列か `.md` の本文が改名前の ID・ファイル名を含む文書だけを読み込み、
    `records` の行のファイルは 1 回だけ読み込んで、全ての要素の書き換えを当ててから 1 回だけ書き出す。
    """
    done: list[tuple[WriteResultItem, DocumentTable]] = []
    scan = _ReferrerScan(rename_needles(plan))
    source = session.target.source
    for doc_id in list(session.docs):
        document = session.docs.get(doc_id)
        # SQLite の表の行の文書: パスが DB ファイルを指すため、文字列として読み込む前に除外する
        if document is not None and source.table(document.kind).sqlite is not None:
            continue
        # 改名前の ID もファイル名も含まない文書は、YAML として読み込まない
        if document is None or doc_id == plan.new_id or not scan.is_candidate(session, document):
            continue
        session.check_deadline()
        item = _rewrite_referrer(session, checker, scan, document, plan, now, index)
        if item is not None:
            done.append(item)
    # records の行のファイルは、全ての要素の書き換えを当てた入れ物を 1 回だけ書き出す
    for records in scan.records.values():
        if records.changed:
            new_text = dump_roundtrip(records.container, original=records.text)
            for changed in records.changed:
                session.check_deadline()
                done.append(_commit_referrer(session, checker, changed, new_text, index))
    return done


def _rewrite_referrer(
    session: WriteSession,
    checker: DocumentChecker,
    scan: _ReferrerScan,
    document: Document,
    plan: RenamePlan,
    now: datetime,
    index: int,
) -> tuple[WriteResultItem, DocumentTable] | None:
    """参照元の候補の文書 1 つを書き換える（records の要素は書き出しを後へ回して None を返す）。"""
    table = session.target.source.table(document.kind)
    text = scan.text(session, document.path)
    records = _records_file(scan, table, document, text)
    if records is not None and document.record_index is not None and table.records is not None:
        current = records_of(records.container, table.records)[document.record_index]
        if not isinstance(current, CommentedMap):
            msg = f"{document.path} の {table.records} の要素が辞書ではありません"
            raise RuntimeError(msg)
        container: CommentedMap | None = None
    else:
        current, container = content_for(table, text, document, document.path)
    changes = rewrite_references(
        current,
        related_column=table.column("related"),
        old_id=plan.old_id,
        new_id=plan.new_id,
        moved=plan.moved,
        base_dir=posixpath.dirname(document.path),
        skip=skip_columns(table),
    )
    body = rewritten_body(session, document, plan, scan.seen)
    if body is not None:
        changes = [*changes, *body[1]]
    if not changes:
        return None
    table = writable_table(table, "id")
    if writes_dates(session, table):
        stamp_dates(current, "update", now, None)
    changed: ChangedDocument = (document, table, changes, {} if body is None else body[0])
    if records is not None:
        records.changed.append(changed)
        return None
    new_text = finish_write(table, current, container, document, text)
    scan.texts[document.path] = new_text
    return _commit_referrer(session, checker, changed, new_text, index)


def _records_file(
    scan: _ReferrerScan, table: DocumentTable, document: Document, text: str
) -> _RecordsFile | None:
    """records の行の文書なら、そのファイルの往復編集の読み込みの結果を 1 回だけ作って返す。"""
    if table.records is None or document.record_index is None:
        return None
    records = scan.records.get(document.path)
    if records is None:
        records = _RecordsFile(text, load_roundtrip(text, file=document.path))
        scan.records[document.path] = records
    return records


def _commit_referrer(
    session: WriteSession,
    checker: DocumentChecker,
    changed: ChangedDocument,
    new_text: str,
    index: int,
) -> tuple[WriteResultItem, DocumentTable]:
    """書き換えた参照元の文書 1 つを検査して記録し、結果の行を返す。"""
    document, table, changes, bodies = changed
    new_document, unchecked = check_and_commit(
        session,
        checker,
        table,
        document.path,
        new_text,
        index=document.record_index,
        doc_id=None,
        new=False,
        previous=document.data,
        bodies=bodies,
    )
    item = WriteResultItem(
        index=index,
        id=new_document.id,
        status="updated",
        version=new_document.version,
        diff=document_diff(document, new_document, bodies),
        unchecked=unchecked,
        references=changes,
    )
    return item, table
