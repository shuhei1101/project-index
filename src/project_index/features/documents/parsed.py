"""ファイル・文書・本文の解析結果と、その鍵の型。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from project_index.shared.hashing import typed_hash
from project_index.shared.json_types import YamlObject

if TYPE_CHECKING:
    # types.py がこのファイルを import するため、型の注釈のみで参照する
    from project_index.features.documents.types import LoadProblem  # noqa: TC004

# 最終使用日時を持つ、解析結果の保存先のテーブル
Table = Literal["parsed_files", "parsed_documents", "parsed_bodies", "schema_checks"]


@dataclass(frozen=True, slots=True)
class RowRef:
    """保存先の行を指す値。"""

    # 保存先を再作成するたびに 1 増える番号。今の世代と違う行は、保存していないものとして扱う
    generation: int
    id: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ParsedFileKey:
    """ファイルの解析結果を 1 件に決める 4 つの値。"""

    source_id: str
    path: str
    content_sha: str
    table_hash: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ParsedDocumentKey:
    """文書の解析結果を 1 件に決める 4 つの値。"""

    source_id: str
    path: str
    table_hash: str
    # 1 ファイル 1 文書は内容の SHA、`records` の要素は値の型を区別するハッシュ
    element_hash: str


@dataclass(slots=True, eq=False, weakref_slot=True)
class ParsedBody:
    """内容ごとに 1 つのみ保持する本文（`row` のみを後から書き換える）。"""

    sha: str
    # 改行を LF に統一した文字列。UTF-8 として読めなければ `None`
    text: str | None
    row: RowRef | None = None


@dataclass(slots=True, eq=False, weakref_slot=True)
class ParsedDocument:
    """場所と日時によらない、文書 1 件の値。

    ワークツリーとリビジョンの間で共有するため、`versions`・`saved_versions`・`row` を除いて書き換えない。
    """

    key: ParsedDocumentKey
    data: YamlObject
    # `name` が無い文書は、名前を補わない
    metadata: YamlObject
    # 本文のファイルを指す要素のみが持つ、配信元の直下からのパス
    body_path: str | None
    # 本文のファイルを指さない文書のみが持つ。`body_path` と両方が `None` の要素は、配信元の外を指す要素
    own_body: ParsedBody | None
    # 本文の SHA → バージョン
    versions: dict[str, str] = field(default_factory=dict[str, str])
    # 保存先に保存した `versions` のキー
    saved_versions: set[str] = field(default_factory=set[str])
    row: RowRef | None = None


@dataclass(frozen=True, slots=True)
class ParsedEntry:
    """ファイルの中の文書 1 件の位置と値。"""

    # `records` の配列の中の番号。1 ファイル 1 文書は `None`
    index: int | None
    document: ParsedDocument


@dataclass(slots=True, eq=False, weakref_slot=True)
class ParsedFile:
    """ファイル 1 つが持つ文書の並びと、文書にできなかった理由。"""

    key: ParsedFileKey
    entries: tuple[ParsedEntry, ...]
    # 内容のみで決まる `unreadable`・`not_mapping` の理由
    problems: tuple[LoadProblem, ...]
    row: RowRef | None = None

    def body_paths(self) -> tuple[str, ...]:
        """文書が指す本文のファイルのパスを、重複を除いた昇順で返却する（無いファイルも含む）。"""
        paths = {entry.document.body_path for entry in self.entries}
        return tuple(sorted(path for path in paths if path is not None))


@dataclass(frozen=True, slots=True)
class DocumentOrigin:
    """1 件の文書を作った値と本文。"""

    document: ParsedDocument
    body: ParsedBody


@dataclass(slots=True)
class LoadCounts:
    """新たに読み込んだ文書の、取得元ごとの件数。"""

    # 値か本文を配信元のファイルから求めた文書
    parsed: int = 0
    # 配信元のファイルを解析せずに、保存先から取得した文書
    stored: int = 0
    # プロセスが既に保持していた値と本文を使用した文書
    shared: int = 0

    def total(self) -> int:
        """3 つの件数の和を返却する。"""
        return self.parsed + self.stored + self.shared

    def add(self, other: LoadCounts) -> None:
        """別の読み込みの件数を足す。"""
        self.parsed += other.parsed
        self.stored += other.stored
        self.shared += other.shared


def share_content(document: ParsedDocument, same: ParsedDocument) -> None:
    """行の定義のみが違う文書の値から、内容とメタデータを共有する（文書の値を共有する前に呼ぶ）。"""
    if same is document:
        return
    document.data = same.data
    # メタデータは行の定義が決めるため、同じ場合のみ共有する
    if typed_hash(document.metadata) == typed_hash(same.metadata):
        document.metadata = same.metadata


def key_digest(key: ParsedFileKey | ParsedDocumentKey) -> bytes:
    """鍵の値を、保存先の `key` 列のバイト列にする。"""
    digest = hashlib.sha256()
    values = (key.source_id, key.path)
    if isinstance(key, ParsedFileKey):
        values = (*values, key.content_sha, key.table_hash)
    else:
        values = (*values, key.table_hash, key.element_hash)
    for value in values:
        # 値の境目が違う鍵を区別するため、値の前に長さを付ける（パスは UTF-8 にできない文字を含みうる）
        raw = value.encode("utf-8", "surrogatepass")
        digest.update(b"%d:" % len(raw) + raw)
    return digest.digest()
