"""作業ツリーのファイルごとの読み込みの結果のキャッシュ。"""

from __future__ import annotations

import hashlib
import os
import threading
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import CacheUnit
from project_index.features.documents.loader import collect_files, load_file
from project_index.features.documents.parse_store import Parsed, ParseStore, with_dates
from project_index.shared.runtime import current_record

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.documents.types import Document, LoadProblem
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.background import BackgroundGate

# 本文のファイルの (パス, 更新日時, 大きさ) の並び
type _BodyStamps = tuple[tuple[str, int, int], ...]
type _CachedFile = tuple[int, int, list[Document], list[LoadProblem], _BodyStamps]
# (ファイルの絶対パス, 文書の行の ID, 文書の行の定義のハッシュ)
type FileKey = tuple[Path, str, str]


def table_hash(table: DocumentTable) -> str:
    """文書の行の定義の全ての項目から作るハッシュを返却する。"""
    return hashlib.sha256(repr(table).encode("utf-8")).hexdigest()


class FileCache:
    """作業ツリーのファイルごとに読み込みの結果を持ち、変わったファイルだけ読み直す。"""

    def __init__(self, gate: BackgroundGate, ledger: CacheLedger) -> None:
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate
        self.ledger = ledger
        self._lock = threading.Lock()
        self._files: dict[FileKey, _CachedFile] = {}
        # (読むフォルダ, 読んだ行の ID の集合) → 前回の読み込みの収集で当たった `_files` のキー
        self._seen_keys: dict[tuple[Path, frozenset[str]], set[FileKey]] = {}
        # 絶対パス → そのパスを持つ `_files` のキー（`_files` と一緒に更新する）
        self._keys_by_path: dict[Path, set[FileKey]] = {}
        # `_files` のキー → 文書を保持している単位と、その逆引き（`_files` と一緒に更新する）
        self._units: dict[FileKey, CacheUnit] = {}
        self._keys_by_unit: dict[CacheUnit, set[FileKey]] = {}
        # PoC: 解析の結果の保存先（無ければ今の処理のまま）
        store = os.environ.get("POC_STORE")
        self.store = ParseStore(store) if store else None
        self._parsed: dict[FileKey, Parsed] = {}
        # 読むフォルダ → 文書に付けた日時の一覧（commit が変わると別のオブジェクトになる）
        self._dates_of: dict[Path, dict[str, FileDates]] = {}

    def load_table(
        self,
        root: Path,
        table: DocumentTable,
        source_id: str,
        dates: dict[str, FileDates],
        files: Sequence[str],
        collected: Sequence[str] | None = None,
    ) -> tuple[list[Document], list[LoadProblem], set[FileKey]]:
        """1 つの文書の行のファイルを集め、変わったファイルだけ再読み込みする。"""
        documents: list[Document] = []
        problems: list[LoadProblem] = []
        seen: set[FileKey] = set()
        unit = CacheUnit(kind="worktree", source=source_id, root=root)
        # 行の定義が変わったら別のキーにして、前の定義で読んだ結果を使わない（行ごとに 1 回だけ求める）
        hashed = table_hash(table)
        # 集め済みのパスがあればそれを使い、無ければ行の範囲で集める
        paths = collect_files(root, table, files=files) if collected is None else collected
        # ファイル 1 件ごとの照合と読み込みを、裏の処理の 1 件にする（要求のスレッドでは何もしない）
        for path in self.gate.each(paths):
            absolute = root / path
            key = (absolute, table.id, hashed)
            seen.add(key)
            try:
                stat = absolute.stat()
            except OSError:
                continue
            with self._lock:
                cached = self._files.get(key)
            # PoC: `preload` が照合を済ませている
            if self.store is not None and cached is not None:
                found, issues = cached[2], cached[3]
            elif (
                cached is not None
                and cached[:2] == (stat.st_mtime_ns, stat.st_size)
                and not any(issue.reason == "missing_body_file" for issue in cached[3])
                and cached[4] == _body_stamps(root, cached[2])
            ):
                found, issues = cached[2], cached[3]
            else:
                found, issues = load_file(root, path, table, source_id=source_id, dates=dates)
                stamps = _body_stamps(root, found)
                with self._lock:
                    # 前の結果より先に保持し、内容が変わらない文書を同じオブジェクトのまま残す
                    found = self.ledger.hold(unit, found)
                    self._drop(key)
                    self._files[key] = (stat.st_mtime_ns, stat.st_size, found, issues, stamps)
                    self._keys_by_path.setdefault(key[0], set()).add(key)
                    self._units[key] = unit
                    self._keys_by_unit.setdefault(unit, set()).add(key)
            documents.extend(found)
            problems.extend(issues)
        return documents, problems, seen

    def preload(
        self,
        root: Path,
        tables: Sequence[DocumentTable],
        source_id: str,
        dates: dict[str, FileDates],
        collected: dict[str, list[str]],
    ) -> None:
        """PoC: 全ての行の変わったファイルを 1 回で保存した結果から取得し、`load_table` の照合に当たるようにする。"""
        if self.store is None:
            return
        unit = CacheUnit(kind="worktree", source=source_id, root=root)
        redate = self._dates_of.get(root) is not dates
        self._dates_of[root] = dates
        wanted: list[tuple[DocumentTable, str, str]] = []
        stats: list[os.stat_result] = []
        for table in tables:
            hashed = table_hash(table)
            for path in collected[table.id]:
                absolute = root / path
                try:
                    stat = absolute.stat()
                except OSError:
                    continue
                cached = self._files.get((absolute, table.id, hashed))
                held = self._parsed.get((absolute, table.id, hashed))
                if (
                    cached is not None
                    and held is not None
                    and cached[:2] == (stat.st_mtime_ns, stat.st_size)
                    and cached[4] == _path_stamps(root, held.body_paths)
                ):
                    # commit が進んだ: 保持している文書の日時だけを付け直す
                    if redate:
                        dated = [with_dates(document, dates) for document in held.documents]
                        if [(d.created, d.updated) for d in dated] != [
                            (d.created, d.updated) for d in cached[2]
                        ]:
                            self._keep((absolute, table.id, hashed), unit, dated, held, cached[:2], cached[4])
                    continue
                wanted.append((table, hashed, path))
                stats.append(stat)
        if not wanted:
            return
        # 更新日時と大きさを先に記録し、その後で内容の SHA を求める（間の書き換えは次の照合で読み直す）
        for (table, hashed, path), stat, parsed in zip(
            wanted, stats, self.store.load_worktree(root, wanted, source_id), strict=True
        ):
            key = (root / path, table.id, hashed)
            found = [with_dates(document, dates) for document in parsed.documents]
            stamps = _path_stamps(root, parsed.body_paths)
            self._keep(key, unit, found, parsed, (stat.st_mtime_ns, stat.st_size), stamps)

    def _keep(
        self,
        key: FileKey,
        unit: CacheUnit,
        found: list[Document],
        parsed: Parsed,
        stat: tuple[int, int],
        stamps: _BodyStamps,
    ) -> None:
        """PoC: 1 つのファイルの文書を保持する。"""
        with self._lock:
            found = self.ledger.hold(unit, found)
            self._drop(key)
            self._files[key] = (*stat, found, parsed.problems, stamps)
            self._parsed[key] = parsed
            self._keys_by_path.setdefault(key[0], set()).add(key)
            self._units[key] = unit
            self._keys_by_unit.setdefault(unit, set()).add(key)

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

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの単位のファイルの結果を全て捨て、合計から減ったバイト数を返却する。"""
        with self._lock:
            freed = sum(self._drop(key) for key in list(self._keys_by_unit.get(unit, ())))
            for group in [group for group in self._seen_keys if group[0] == unit.root]:
                del self._seen_keys[group]
            return freed

    def _drop(self, key: FileKey) -> int:
        """1 つのキーの結果を捨て、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        cached = self._files.pop(key, None)
        self._parsed.pop(key, None)
        if cached is None:
            return 0
        unit = self._units.pop(key)
        _discard_key(self._keys_by_path, key[0], key)
        _discard_key(self._keys_by_unit, unit, key)
        return self.ledger.release(unit, cached[2])


def _discard_key[K](index: dict[K, set[FileKey]], name: K, key: FileKey) -> None:
    """逆引きからキーを除き、キーが無くなった行ごと捨てる。"""
    keys = index[name]
    keys.discard(key)
    if not keys:
        del index[name]


def _body_stamps(root: Path, documents: Sequence[Document]) -> _BodyStamps:
    """文書が指す本文のファイルの (パス, 更新日時, 大きさ) を、パスの順に返却する。"""
    stamps: list[tuple[str, int, int]] = []
    for path in sorted({d.body_path for d in documents if d.body_path is not None}):
        try:
            stat = (root / path).stat()
        except OSError:
            continue
        stamps.append((path, stat.st_mtime_ns, stat.st_size))
    return tuple(stamps)


def _path_stamps(root: Path, paths: Sequence[str]) -> _BodyStamps:
    """本文のファイルの (パス, 更新日時, 大きさ) を返す（無いファイルは更新日時と大きさを -1 にする）。"""
    stamps: list[tuple[str, int, int]] = []
    for path in paths:
        try:
            stat = os.stat(f"{root}/{path}")
            stamps.append((path, stat.st_mtime_ns, stat.st_size))
        except OSError:
            stamps.append((path, -1, -1))
    return tuple(stamps)
