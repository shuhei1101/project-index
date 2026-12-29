"""作業ツリーのファイルごとの読み込みの結果のキャッシュ。"""

from __future__ import annotations

import dataclasses
import hashlib
import threading
from dataclasses import dataclass, field
from os import stat_result
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import CacheUnit
from project_index.features.documents.dates_cache import DateStamps, date_stamps
from project_index.features.documents.file_contents import (
    GIT_MIN_FILES,
    MISSING_STAMP,
    WorktreeContents,
)
from project_index.features.documents.loader import collect_files
from project_index.features.documents.parse_build import with_dates
from project_index.features.documents.parse_database import WaitBudget
from project_index.features.documents.parse_reader import ReadItem
from project_index.features.documents.parsed import LoadCounts, ParsedFile
from project_index.features.documents.types import Document, LoadProblem
from project_index.shared.runtime import current_record
from project_index.shared.timeouts import current_timeouts

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.documents.parse_reader import ParseReader, ReadFile
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.background import BackgroundGate

# (ファイルの絶対パス, 文書の行の ID, 文書の行の定義のハッシュ)
type FileKey = tuple[Path, str, str]


def table_hash(table: DocumentTable) -> str:
    """文書の行の定義の全ての項目から作るハッシュを返却する。"""
    return hashlib.sha256(repr(table).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class CachedFile:
    """1 つのファイルの照合の値と、読み込んだ文書。"""

    mtime_ns: int
    size: int
    # 文書が指す本文のファイルの (パス, 更新日時, 大きさ)。パスの順で、無いファイルは −1
    bodies: tuple[tuple[str, int, int], ...]
    dates: DateStamps
    parsed: ParsedFile
    # 日時を付けた文書
    documents: list[Document]
    problems: list[LoadProblem]


@dataclass(frozen=True, slots=True)
class LoadedTables:
    """1 回の読み込みの文書・理由・該当したキー・件数。"""

    # 行の順、行の中はパスの順
    documents: list[Document] = field(default_factory=list[Document])
    problems: list[LoadProblem] = field(default_factory=list[LoadProblem])
    seen: set[FileKey] = field(default_factory=set["FileKey"])
    counts: LoadCounts = field(default_factory=LoadCounts)


@dataclass(frozen=True, slots=True)
class _Pending:
    """読み込むファイルと、読み込む前に取得した `stat`。"""

    key: FileKey
    item: ReadItem
    stat: stat_result


class FileCache:
    """作業ツリーのファイルごとに読み込みの結果を持ち、変わったファイルだけ読み直す。"""

    def __init__(self, gate: BackgroundGate, ledger: CacheLedger, parses: ParseReader) -> None:
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate
        self.ledger = ledger
        self.parses = parses
        self._lock = threading.Lock()
        self._files: dict[FileKey, CachedFile] = {}
        # (読むフォルダ, 読んだ行の ID の集合) → 前回の読み込みの収集で当たった `_files` のキー
        self._seen_keys: dict[tuple[Path, frozenset[str]], set[FileKey]] = {}
        # 絶対パス → そのパスを持つ `_files` のキー（`_files` と一緒に更新する）
        self._keys_by_path: dict[Path, set[FileKey]] = {}
        # `_files` のキー → 文書を保持している単位と、その逆引き（`_files` と一緒に更新する）
        self._units: dict[FileKey, CacheUnit] = {}
        self._keys_by_unit: dict[CacheUnit, set[FileKey]] = {}

    def load_tables(
        self,
        root: Path,
        tables: Sequence[DocumentTable],
        source_id: str,
        dates: dict[str, FileDates],
        files: Sequence[str],
        collected: Mapping[str, Sequence[str]] | None = None,
    ) -> LoadedTables:
        """文書の行のファイルを集め、変わったファイルのみを 1 回にまとめて読み込む。"""
        unit = CacheUnit(kind="worktree", source=source_id, root=root)
        loaded = LoadedTables()
        found: dict[FileKey, CachedFile] = {}
        order: list[FileKey] = []
        pending: list[_Pending] = []
        for table in tables:
            # 行の定義が変わったら別のキーにして、前の定義で読んだ結果を使わない（行ごとに 1 回だけ求める）
            hashed = table_hash(table)
            # 集め済みのパスがあればそれを使い、無ければ行の範囲で集める
            paths = (
                collect_files(root, table, files=files)
                if collected is None
                else collected[table.id]
            )
            # ファイル 1 件ごとの照合を、裏の処理の 1 件にする（要求のスレッドでは何もしない）
            for path in self.gate.each(paths):
                absolute = root / path
                key = (absolute, table.id, hashed)
                loaded.seen.add(key)
                try:
                    stat = absolute.stat()
                except OSError:
                    continue
                order.append(key)
                fresh = self._fresh(key, unit, path, stat, dates)
                # 変わっていない: 保持している結果を使う。変わった: まとめて読み込む
                if fresh is not None:
                    found[key] = fresh
                else:
                    pending.append(_Pending(key, ReadItem(path, table, hashed), stat))
        found |= self._read(root, unit, pending, dates, loaded.counts)
        for key in order:
            loaded.documents.extend(found[key].documents)
            loaded.problems.extend(found[key].problems)
        return loaded

    def discard(self, root: Path, kind_ids: set[str], seen_keys: set[FileKey]) -> None:
        """前回の読み込みで当たり今回当たらなかったファイルのキャッシュだけを捨てる。

        `_files` 全体はたどらず、同じ読むフォルダ・同じ行の前回のキーだけをたどる。
        """
        group = (root, frozenset(kind_ids))
        with self._lock:
            previous = self._seen_keys.get(group, set())
            for key in previous - seen_keys:
                self._drop(key)
            self._seen_keys[group] = set(seen_keys)
        record = current_record()
        if record is not None:
            record.add_scanned(len(previous))

    def invalidate(self, paths: set[Path]) -> None:
        """書き込んだファイルのキャッシュを捨てる（パスごとのキーを引き、`_files` 全体はたどらない）。"""
        with self._lock:
            for path in paths:
                for key in list(self._keys_by_path.get(path, ())):
                    self._drop(key)

    def clear(self) -> None:
        """全てのキャッシュを捨てる。"""
        with self._lock:
            for key in list(self._files):
                self._drop(key)
            self._seen_keys.clear()

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元以外のファイルの結果を捨てる。"""
        with self._lock:
            units = [unit for unit in self._keys_by_unit if unit.source not in kept]
            dropped = {key for unit in units for key in self._keys_by_unit[unit]}
            for key in dropped:
                self._drop(key)
            # 同じフォルダを使用する残す配信元のキーは残す
            remaining = {group: keys - dropped for group, keys in self._seen_keys.items()}
            self._seen_keys = {group: keys for group, keys in remaining.items() if keys}

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの単位のファイルの結果を全て捨て、合計から減ったバイト数を返却する。"""
        with self._lock:
            freed = sum(self._drop(key) for key in list(self._keys_by_unit.get(unit, ())))
            for group in [group for group in self._seen_keys if group[0] == unit.root]:
                del self._seen_keys[group]
            return freed

    def _fresh(
        self,
        key: FileKey,
        unit: CacheUnit,
        path: str,
        stat: stat_result,
        dates: dict[str, FileDates],
    ) -> CachedFile | None:
        """変わっていないファイルの結果を、今の日時にして返却する（変わったか保持していなければ `None`）。"""
        with self._lock:
            cached = self._files.get(key)
        if (
            cached is None
            or (cached.mtime_ns, cached.size) != (stat.st_mtime_ns, stat.st_size)
            or any(_stamp(unit.root / body[0]) != body[1:] for body in cached.bodies)
        ):
            return None
        stamps = date_stamps(path, cached.documents, dates)
        # commit のみをしたファイルは、内容が同じまま Git の日時が変わる: 解析せずに日時のみを付け直す
        if stamps == cached.dates:
            return cached
        documents = [with_dates(document, dates) for document in cached.documents]
        return self._hold(key, unit, dataclasses.replace(cached, documents=documents, dates=stamps))

    def _read(
        self,
        root: Path,
        unit: CacheUnit,
        pending: Sequence[_Pending],
        dates: dict[str, FileDates],
        counts: LoadCounts,
    ) -> dict[FileKey, CachedFile]:
        """変わったファイルを 1 回にまとめて読み込んで保持し、件数を `counts` に足す。"""
        if not pending:
            return {}
        contents = WorktreeContents(root, use_index=len(pending) >= GIT_MIN_FILES)
        files, read_counts = self.parses.read(
            [item.item for item in pending],
            contents,
            source_id=unit.source,
            wait=WaitBudget(current_timeouts().parse_store_load_sec),
        )
        counts.add(read_counts)
        return {
            item.key: self._hold(item.key, unit, _to_cached(item, file, contents, dates))
            for item, file in zip(pending, files, strict=True)
        }

    def _hold(self, key: FileKey, unit: CacheUnit, cached: CachedFile) -> CachedFile:
        """1 つのファイルの結果を保持し、台帳が共有する文書に置き換えた結果を返却する。"""
        with self._lock:
            # 前の結果より先に保持し、内容が変わらない文書を同じオブジェクトのまま残す
            held = dataclasses.replace(cached, documents=self.ledger.hold(unit, cached.documents))
            self._drop(key)
            self._files[key] = held
            self._keys_by_path.setdefault(key[0], set()).add(key)
            self._units[key] = unit
            self._keys_by_unit.setdefault(unit, set()).add(key)
        return held

    def _drop(self, key: FileKey) -> int:
        """1 つのキーの結果を捨て、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        cached = self._files.pop(key, None)
        if cached is None:
            return 0
        unit = self._units.pop(key)
        _discard_key(self._keys_by_path, key[0], key)
        _discard_key(self._keys_by_unit, unit, key)
        return self.ledger.release(unit, cached.documents)


def _discard_key[K](index: dict[K, set[FileKey]], name: K, key: FileKey) -> None:
    """逆引きからキーを除き、キーが無くなった行ごと捨てる。"""
    keys = index[name]
    keys.discard(key)
    if not keys:
        del index[name]


def _stamp(path: Path) -> tuple[int, int]:
    """ファイルの（更新日時, 大きさ）を返却する（無いファイルは −1）。"""
    try:
        stat = path.stat()
    except OSError:
        return MISSING_STAMP
    return stat.st_mtime_ns, stat.st_size


def _to_cached(
    pending: _Pending, file: ReadFile, contents: WorktreeContents, dates: dict[str, FileDates]
) -> CachedFile:
    """読み込んだファイルに日時を付け、読み込む前の更新日時と大きさを照合の値にする。"""
    documents = [with_dates(document, dates) for document in file.documents]
    return CachedFile(
        mtime_ns=pending.stat.st_mtime_ns,
        size=pending.stat.st_size,
        bodies=tuple((path, *contents.body_stamp(path)) for path in file.parsed.body_paths()),
        dates=date_stamps(pending.item.path, documents, dates),
        parsed=file.parsed,
        documents=documents,
        problems=file.problems,
    )
