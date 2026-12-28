"""書き込みの作業状態（作業中の文書・変更を当てるファイル・本文）と、作業状態の上の共通の処理。"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, assert_never

from ruamel.yaml.comments import CommentedMap

from project_index.features.access.types import Target
from project_index.features.changes.compare import diff_lines
from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import set_field
from project_index.features.documents.loader import documents_from_text
from project_index.features.documents.store import DocumentStore
from project_index.features.documents.types import Document
from project_index.features.sources.types import (
    DocumentTable,
)
from project_index.features.validation.markdown import UncheckedKey
from project_index.features.write.record_appends import (
    RecordAppends,
    merge_record_appends,
    records_of,
)
from project_index.shared.deadline import Deadline
from project_index.shared.errors import (
    InvalidArgumentError,
    ProjectIndexError,
    ValidationFailedError,
    VersionMismatchError,
    Violation,
)
from project_index.shared.files import replace_files
from project_index.shared.hashing import value_hash
from project_index.shared.json_types import YamlObject
from project_index.shared.timeouts import current_timeouts
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from pathlib import Path

    from project_index.features.seen.types import LastRead
    from project_index.shared.json_types import YamlMapping

from project_index.features.write.operations import invalid_argument

# 操作の適用の途中で書き込みの期限を過ぎたときの次の手順
SPLIT_OR_RETRY_STEP = "1 回の操作の件数を分けるか、時間を置いてから再実行してください"


def check_version(
    document: Document, expected: str | Mapping[str, str], *, last_read: LastRead | None
) -> None:
    """`expected_version` が今の文書と同じかを確かめる。"""
    if isinstance(expected, str):
        same = document.version == expected
    else:
        same = all(
            value_hash(get_field(document.data, path)) == digest
            for path, digest in expected.items()
        )
    if same:
        return
    diff = diff_lines(last_read.content, document.body) if last_read is not None else ""
    raise VersionMismatchError(
        message=f"{document.id} は参照した後に変わっています（今のバージョン {document.version}）",
        doc_id=document.id,
        current=document.version,
        diff=diff,
        next_steps=["search_docs で再取得してから、新しいバージョンで再実行してください"],
    )


@dataclass(frozen=True)
class Snapshot:
    """操作の前の作業状態。"""

    docs: dict[str, Document]
    pending: dict[str, str | None]
    bodies: dict[str, str | None]
    markdown_stopped: str | None
    # `records` の配列へ追加する、まだ `pending` へまとめていない要素
    appends: dict[tuple[str, str], tuple[YamlObject, ...]]


# 文書ごとの検査の結果（違反と点検できなかったキー）
type CheckResult = tuple[list[Violation], list[UncheckedKey]]


@dataclass
class WriteSession:
    """1 回の書き込み・削除の作業状態（今の文書と、書き込み前の新しい内容）。"""

    store: DocumentStore
    target: Target
    docs: dict[str, Document] = field(default_factory=dict[str, Document])
    pending: dict[str, str | None] = field(default_factory=dict[str, str | None])
    # 本文のファイルの新しい内容（`None` は消す）。管理用の YAML より先に書く
    bodies: dict[str, str | None] = field(default_factory=dict[str, str | None])
    tables: dict[str, DocumentTable] = field(default_factory=dict[str, DocumentTable])
    # mdmark の CLI が無い・制限時間を超えたときの理由。後の操作の点検を飛ばす
    markdown_stopped: str | None = None
    # 書き込みの期限（文書の MCP から呼ばれたときだけ）。検査と点検の制限時間を切る
    deadline: Deadline | None = None
    # 検査と記録の入力のハッシュ → 違反と点検できなかったキー。`snapshot`・`restore` の対象にしない
    # （`atomic` でない適用し直しの周回で使い回す）
    check_results: dict[str, CheckResult] = field(default_factory=dict[str, "CheckResult"])
    # (ファイルのパス, 種類の ID) → `docs` にある文書の ID。差し替える文書を全件をたどらずに引く
    file_ids: dict[tuple[str, str], list[str]] = field(
        default_factory=dict[tuple[str, str], list[str]]
    )
    # `records` の配列へ追加する、まだ `pending` へまとめていない要素（`docs` にはその文書も入る）
    appends: RecordAppends = field(default_factory=RecordAppends)

    def __post_init__(self) -> None:
        self.docs = {document.id: document for document in self.store.load(self.target).documents}
        self.file_ids = _ids_by_file(self.docs)

    @property
    def source_id(self) -> str:
        return self.target.source.id

    def text(self, path: str) -> str:
        """ファイルの内容（まだ書いていない新しい内容があればそれ）。"""
        merge_record_appends(self, path)
        pending = self.pending.get(path)
        if pending is not None:
            return pending
        return (self.target.base / path).read_text(encoding="utf-8")

    def exists(self, path: str) -> bool:
        """ファイルがあるか（書く予定のものと、追加する要素を保持しているものを含む）。"""
        if self.appends.has(path):
            return True
        if path in self.pending:
            return self.pending[path] is not None
        return (self.target.base / path).is_file()

    def read_body(self, path: str, bodies: Mapping[str, str | None] | None = None) -> str | None:
        """本文のファイルの内容（書く予定の内容があればそれ。無いファイルは `None`）。"""
        for overlay in (bodies or {}, self.bodies):
            if path in overlay:
                return overlay[path]
        absolute = self.target.base / path
        try:
            return absolute.read_text(encoding="utf-8") if absolute.is_file() else None
        except OSError, UnicodeDecodeError:
            return None

    def body_exists(self, path: str) -> bool:
        """本文のファイルがあるか（書く予定のものを含む）。"""
        return self.read_body(path) is not None

    def build(
        self,
        path: str,
        text: str,
        table: DocumentTable,
        bodies: Mapping[str, str | None] | None = None,
        *,
        first_index: int = 0,
    ) -> list[Document]:
        """内容から文書を組み立てる（書かずに確かめる）。本文は書く予定の内容で読む。"""
        found, _ = documents_from_text(
            text,
            self.target.base,
            path,
            table,
            source_id=self.source_id,
            read_body=lambda body_path: self.read_body(body_path, bodies),
            first_index=first_index,
        )
        return found

    def commit(
        self,
        path: str,
        text: str | None,
        table: DocumentTable,
        documents: list[Document] | None = None,
    ) -> None:
        """新しい内容を記録し、今の文書をそれに差し替える（`documents` は `text` から作成済みの文書）。"""
        self.pending[path] = text
        # `text` は、保持した要素を含む内容から作られている
        self.appends.drop(path)
        key = (path, table.id)
        for doc_id in self.file_ids.pop(key, []):
            document = self.docs.get(doc_id)
            # 同じ ID の文書がほかのファイルにあるときは、そちらを残す
            if document is not None and (document.path, document.kind) == key:
                del self.docs[doc_id]
        if text is None:
            return
        built = self.build(path, text, table) if documents is None else documents
        self.docs.update({document.id: document for document in built})
        self.file_ids[key] = [document.id for document in built]

    def check_deadline(self) -> None:
        """書き込みの期限を過ぎていれば、件数を分けるか時間を置く案内を添えて超過を送る。"""
        if self.deadline is not None and self.deadline.remaining() <= 0:
            raise self.deadline.exceeded(SPLIT_OR_RETRY_STEP)

    def snapshot(self) -> Snapshot:
        """操作の前の状態を返す（失敗した操作の変更を戻すため）。"""
        return Snapshot(
            docs=dict(self.docs),
            pending=dict(self.pending),
            bodies=dict(self.bodies),
            markdown_stopped=self.markdown_stopped,
            appends=dict(self.appends.elements),
        )

    def restore(self, snapshot: Snapshot) -> None:
        """操作の前の状態へ戻す（控えは変えず、同じ控えへ何度でも戻せる）。"""
        self.docs = dict(snapshot.docs)
        self.file_ids = _ids_by_file(self.docs)
        self.pending = dict(snapshot.pending)
        self.bodies = dict(snapshot.bodies)
        self.markdown_stopped = snapshot.markdown_stopped
        self.appends.elements = dict(snapshot.appends)

    def write_pending(self) -> list[Path]:
        """記録した内容をファイルへ書き、消す予定のファイルを消して、触ったパスを返す。"""
        bodies = {self.target.base / path: text for path, text in self.bodies.items()}
        pending = {self.target.base / path: text for path, text in self.pending.items()}
        # 本文のファイルを全て書いてから、それを指す管理用の YAML を書く
        replace_files(bodies)
        replace_files(pending)
        touched = [*bodies, *pending]
        self.store.invalidate(touched)
        # 次の読み込みで解析し直さないよう、期限までの残りの時間の中で登録する
        load_sec = current_timeouts().parse_store_load_sec
        wait_sec = load_sec if self.deadline is None else self.deadline.cap(load_sec)
        self.store.register(self.target, touched, wait_sec=wait_sec)
        return touched


def _ids_by_file(docs: Mapping[str, Document]) -> dict[tuple[str, str], list[str]]:
    """文書の ID を、ファイルのパスと種類の ID ごとにまとめる。"""
    found: dict[tuple[str, str], list[str]] = {}
    for document in docs.values():
        found.setdefault((document.path, document.kind), []).append(document.id)
    return found


def prefixed_violations(index: int, error: ProjectIndexError) -> list[Violation]:
    """失敗した操作の違反を、添字つきのパスにそろえる。"""
    if isinstance(error, InvalidArgumentError | ValidationFailedError):
        # `replace` で、書き込みの違反が持つスキーマの説明（`schema`）も保つ
        return [
            dataclasses.replace(
                violation,
                path=violation.path
                if violation.path.startswith("operations[")
                else f"operations[{index}].{violation.path}",
                index=index,
                doc=None,
            )
            for violation in error.violations
        ]
    return [
        Violation(
            path=f"operations[{index}]",
            rule=error.message,
            fix=" ".join(error.next_steps),
            index=index,
        )
    ]


def stamp_dates(
    content: YamlObject,
    op: Literal["create", "update", "replace"],
    now: datetime,
    old: YamlMapping | None,
) -> None:
    """Git 管理外の配信元では `created`・`updated` を入れる。"""
    stamp = now.isoformat()
    match op:
        case "create":
            set_field(content, "created", stamp)
        case "replace":
            created = old.get("created") if old else None
            set_field(content, "created", created or stamp)
        case "update":
            pass
        case _:
            assert_never(op)
    set_field(content, "updated", stamp)


def writes_dates(session: WriteSession, table: DocumentTable) -> bool:
    """書き換える文書に `created`・`updated` を付けるか（Git 管理外で、種類の行が許すとき）。"""
    return not session.target.source.is_git and table.write_dates


def content_for(
    table: DocumentTable, text: str, document: Document | None, path: str
) -> tuple[CommentedMap, CommentedMap]:
    """ファイルの内容から、操作を当てる対象（辞書）と、書き戻すための入れ物を返す。"""
    file_map = load_roundtrip(text, file=path)
    if table.records is not None and document is not None and document.record_index is not None:
        record = records_of(file_map, table.records)[document.record_index]
        if not isinstance(record, CommentedMap):
            msg = f"{path} の {table.records} の要素が辞書ではありません"
            raise RuntimeError(msg)
        return record, file_map
    return file_map, file_map


def finish_write(
    table: DocumentTable,
    content: YamlMapping,
    container: CommentedMap | None,
    document: Document | None,
    original: str,
) -> str:
    """操作を当てた内容を、元のファイルの配列の字下げのまま、ファイルの内容の文字列にする。"""
    if (
        table.records is not None
        and document is not None
        and document.record_index is not None
        and container is not None
    ):
        records_of(container, table.records)[document.record_index] = content
        return dump_roundtrip(container, original=original)
    return dump_roundtrip(
        CommentedMap(content) if not isinstance(content, CommentedMap) else content,
        original=original,
    )


def new_document(documents: list[Document], index: int | None, doc_id: str | None) -> Document:
    """ファイルから組み立てた文書のうち、操作の対象を選ぶ。"""
    if index is not None:
        for document in documents:
            if document.record_index == index:
                return document
    if doc_id is not None:
        for document in documents:
            if document.id == doc_id:
                return document
    return documents[0]


def document_diff(before: Document | None, after: Document, body: Mapping[str, str]) -> str:
    """差分の行。本文のファイルを持つ文書は、要素の差分の後に本文のファイルの差分を並べる。"""
    if after.body_path is None:
        return diff_lines("" if before is None else before.body, after.body)
    element = diff_lines(
        "" if before is None else _element_text(before.data), _element_text(after.data)
    )
    if after.body_path not in body:
        return element
    lines = [element] if element else []
    lines += [
        f"@@ {after.body_path}",
        diff_lines("" if before is None or before.body_path is None else before.body, after.body),
    ]
    return "\n".join(lines)


def _element_text(data: YamlMapping) -> str:
    """`records` の要素を YAML に書き出した文字列。"""
    return dump_roundtrip(data if isinstance(data, CommentedMap) else CommentedMap(data))


def unique_tables(tables: list[DocumentTable]) -> list[DocumentTable]:
    """文書の行を ID の重なりを除いて、出た順に返す。"""
    return list({table.id: table for table in tables}.values())


def writable_table(table: DocumentTable, path: str) -> DocumentTable:
    """書き込みを許す種類の行を返す（許さなければ `InvalidArgumentError`）。"""
    if not table.is_writable:
        raise invalid_argument(
            [
                Violation(
                    path=path,
                    rule=f"{table.id} は書き込みを許していません",
                    fix="documents[].writable を確認してください",
                )
            ]
        )
    return table


def skip_columns(table: DocumentTable) -> list[str]:
    """参照の書き換えと置換で触らない列（ID の列と `body_file` の列）。"""
    columns = [table.column("id")]
    if table.body_file is not None:
        columns.append(table.body_file)
    return columns
