"""文書のキャッシュが保持している文書の共有・大きさの見積もり・使用した順の台帳。"""

import sys
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from project_index.shared.runtime import BYTES_PER_MB, CacheUsageRow

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from project_index.features.documents.types import Document

__all__ = [
    "DATE_ENTRY_BYTES",
    "RSS_FACTOR",
    "WALK_ENTRY_BYTES",
    "CacheKind",
    "CacheLedger",
    "CacheUnit",
    "document_weight",
]

# 本文と値の辞書を除く、文書 1 件のメタデータ・索引などのバイト数。
# VALUE_FACTOR とともに、6 つの配信元（文書 1,461〜6,115 件）で、要素をたどった合計との差が -2〜+6% になる値
DOCUMENT_BYTES = 3200
# 本文の大きさに対する、本文と同じ内容の値の辞書の大きさの倍率
VALUE_FACTOR = 1.2
# 要素の大きさの合計に対する、RSS の増加の倍率（全種類の破棄の前後の RSS の差 3,037 MB ÷ 要素の合計 2,337 MB）
RSS_FACTOR = 1.3
# ファイル 1 つの日時（パスを含む）のバイト数（4 つの配信元の実測 73〜93 バイト）
DATE_ENTRY_BYTES = 90
# ワークツリーのファイル 1 つのパスと、フォルダの更新日時の分のバイト数（4 つの配信元の実測 120〜129 バイト）
WALK_ENTRY_BYTES = 125

type CacheKind = Literal["worktree", "revision", "dates", "sqlite"]
# (配信元の ID, 種類, パス, 要素の番号, バージョン, 作成日時, 更新日時)
type _SharedKey = tuple[str, str, str, int | None, str, datetime | None, datetime | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class CacheUnit:
    """まとめて破棄するキャッシュの 1 単位を指すキー。"""

    kind: CacheKind
    # 配信元の ID
    source: str
    # worktree は読むフォルダ、revision は repo_root、dates は作業ツリー、sqlite は配信元のフォルダ
    root: Path
    # dates は commit と配信元の直下の相対パス、sqlite は行の ID と行の定義のハッシュ
    key: str = ""


def document_weight(document: Document) -> int:
    """文書 1 件が使用するメモリを、要素をたどらずに見積もる。"""
    body = sys.getsizeof(document.body)
    size: float = body + DOCUMENT_BYTES
    # 本文のファイルを持たない: 本文と同じ内容の値の辞書も持つ
    if document.body_path is None:
        size += body * VALUE_FACTOR
    return int(size * RSS_FACTOR)


def _shared_key(document: Document) -> _SharedKey:
    """内容が同じ可能性のある文書を引くキーを返却する。"""
    return (
        document.source_id,
        document.kind,
        document.path,
        document.record_index,
        document.version,
        document.created,
        document.updated,
    )


class CacheLedger:
    """単位ごとに保持している文書と大きさ、使用した順を持ち、内容が同じ文書を 1 つのオブジェクトで共有する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # id(文書) → (文書, 大きさの見積もり, 保持している単位の数)
        self._held: dict[int, tuple[Document, int, int]] = {}
        self._shared: dict[_SharedKey, Document] = {}
        # 単位 → id(文書) → その単位の中で保持した回数
        self._documents: dict[CacheUnit, dict[int, int]] = {}
        # 単位 → 文書以外の (要素の数, バイト数)
        self._extras: dict[CacheUnit, tuple[int, int]] = {}
        # 使用した順（末尾が最後に使用した単位）の、単位 → 大きさ
        self._sizes: OrderedDict[CacheUnit, int] = OrderedDict()
        # 共有する文書を 1 回のみ数えた合計
        self._total = 0

    @property
    def total(self) -> int:
        """共有する文書を 1 回のみ数えた大きさの合計を返却する。"""
        return self._total

    def hold(self, unit: CacheUnit, documents: Sequence[Document]) -> list[Document]:
        """文書を単位が保持するものとして記録し、内容が同じ文書は保持済みのオブジェクトに置き換えて返却する。"""
        with self._lock:
            held = [self._hold(unit, document) for document in documents]
            self._touch(unit)
            return held

    def release(self, unit: CacheUnit, documents: Sequence[Document]) -> int:
        """単位が保持している文書を除き、合計から減ったバイト数を返却する。"""
        with self._lock:
            return sum(self._release(unit, document) for document in documents)

    def set_extra(self, unit: CacheUnit, *, entries: int, size: int) -> int:
        """単位の文書以外の要素の数と大きさを置き換え、合計から減ったバイト数を返却する。"""
        with self._lock:
            _, before = self._extras.pop(unit, (0, 0))
            # 0: 記録を除く
            if size:
                self._extras[unit] = (entries, size)
            self._resize(unit, size - before)
            self._total += size - before
            return max(0, before - size)

    def use(self, unit: CacheUnit) -> None:
        """単位を最後に使用したものにする（使用した順を変えるのは `hold` と `use` のみ）。"""
        with self._lock:
            self._touch(unit)

    def oldest(self) -> CacheUnit | None:
        """最も前に使用した単位を返却する（残りが 1 単位以下なら `None`）。"""
        with self._lock:
            return next(iter(self._sizes)) if len(self._sizes) > 1 else None

    def last(self) -> tuple[CacheUnit, int] | None:
        """最後に使用した単位と、その大きさを返却する。"""
        with self._lock:
            return next(reversed(self._sizes.items()), None)

    def count(self) -> int:
        """保持している単位の数を返却する。"""
        with self._lock:
            return len(self._sizes)

    def row(self, unit: CacheUnit) -> CacheUsageRow:
        """1 つの単位の内訳を返却する。"""
        with self._lock:
            return self._row(unit)

    def rows(self) -> list[CacheUsageRow]:
        """種類と配信元ごとに合計した内訳を、種類・配信元の順に返却する。"""
        with self._lock:
            sums: dict[tuple[str, str], tuple[int, int]] = {}
            for unit, size in self._sizes.items():
                entries, total = sums.get((unit.kind, unit.source), (0, 0))
                sums[unit.kind, unit.source] = (entries + self._entries(unit), total + size)
        return [
            CacheUsageRow(kind=kind, source=source, entries=entries, mb=size / BYTES_PER_MB)
            for (kind, source), (entries, size) in sorted(sums.items())
        ]

    def _hold(self, unit: CacheUnit, document: Document) -> Document:
        """文書 1 件を保持し、使用する文書を返却する（`_lock` の中で呼ぶ）。"""
        key = _shared_key(document)
        shared = self._shared.get(key)
        # 全ての項目が等しい文書を保持済み: そのオブジェクトを使用する
        kept = shared if shared is not None and shared == document else document
        counts = self._documents.setdefault(unit, {})
        # この単位で保持済み: 回数のみを増やす
        if id(kept) in counts:
            counts[id(kept)] += 1
            return kept
        _, weight, units = self._held.get(id(kept)) or (kept, document_weight(kept), 0)
        # どの単位も保持していなかった: 合計に加える
        if units == 0:
            self._total += weight
            self._shared.setdefault(key, kept)
        self._held[id(kept)] = (kept, weight, units + 1)
        counts[id(kept)] = 1
        self._resize(unit, weight)
        return kept

    def _release(self, unit: CacheUnit, document: Document) -> int:
        """文書 1 件を 1 回解放し、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        counts = self._documents[unit]
        counts[id(document)] -= 1
        # 同じ単位がまだ保持している
        if counts[id(document)]:
            return 0
        del counts[id(document)]
        if not counts:
            del self._documents[unit]
        kept, weight, units = self._held[id(document)]
        self._resize(unit, -weight)
        # ほかの単位が保持している: 合計には残す
        if units > 1:
            self._held[id(document)] = (kept, weight, units - 1)
            return 0
        del self._held[id(document)]
        key = _shared_key(document)
        if self._shared.get(key) is document:
            del self._shared[key]
        self._total -= weight
        return weight

    def _resize(self, unit: CacheUnit, delta: int) -> None:
        """単位の大きさを増減し、0 になった単位を除く（使用した順は変えない）。"""
        size = self._sizes.get(unit, 0) + delta
        if size:
            self._sizes[unit] = size
        else:
            self._sizes.pop(unit, None)

    def _touch(self, unit: CacheUnit) -> None:
        """単位を最後に使用したものにする（無ければ何もしない）。"""
        if unit in self._sizes:
            self._sizes.move_to_end(unit)

    def _entries(self, unit: CacheUnit) -> int:
        """文書の件数と、文書以外の要素の数の和を返却する。"""
        return len(self._documents.get(unit, ())) + self._extras.get(unit, (0, 0))[0]

    def _row(self, unit: CacheUnit) -> CacheUsageRow:
        """1 つの単位の内訳を作る（`_lock` の中で呼ぶ）。"""
        return CacheUsageRow(
            kind=unit.kind,
            source=unit.source,
            entries=self._entries(unit),
            mb=self._sizes.get(unit, 0) / BYTES_PER_MB,
        )
