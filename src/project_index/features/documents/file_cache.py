"""作業ツリーのファイルごとの読み込みの結果のキャッシュ。"""

from __future__ import annotations

import hashlib
import threading
from typing import TYPE_CHECKING

from project_index.features.documents.budget import documents_weight
from project_index.features.documents.loader import collect_files, load_file
from project_index.shared.runtime import current_record

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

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

    def __init__(self, gate: BackgroundGate) -> None:
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate
        self._lock = threading.Lock()
        self._files: dict[FileKey, _CachedFile] = {}
        # PoC: 読むフォルダごとの大きさの見積もりと、キーごとの (読むフォルダ, 大きさ)
        self._root_bytes: dict[Path, int] = {}
        self._weights: dict[FileKey, tuple[Path, int]] = {}
        # (読むフォルダ, 読んだ行の ID の集合) → 前回の読み込みの収集で当たった `_files` のキー
        self._seen_keys: dict[tuple[Path, frozenset[str]], set[FileKey]] = {}
        # 絶対パス → そのパスを持つ `_files` のキー（`_files` と一緒に更新する）
        self._keys_by_path: dict[Path, set[FileKey]] = {}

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
            if (
                cached is not None
                and cached[:2] == (stat.st_mtime_ns, stat.st_size)
                and not any(issue.reason == "missing_body_file" for issue in cached[3])
                and cached[4] == _body_stamps(root, cached[2])
            ):
                found, issues = cached[2], cached[3]
            else:
                found, issues = load_file(root, path, table, source_id=source_id, dates=dates)
                stamps = _body_stamps(root, found)
                weight = documents_weight(found)
                with self._lock:
                    self._unweigh(key)
                    self._weights[key] = (root, weight)
                    self._root_bytes[root] = self._root_bytes.get(root, 0) + weight
                    self._files[key] = (stat.st_mtime_ns, stat.st_size, found, issues, stamps)
                    self._keys_by_path.setdefault(key[0], set()).add(key)
            documents.extend(found)
            problems.extend(issues)
        return documents, problems, seen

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
            self._files.clear()
            self._weights.clear()
            self._root_bytes.clear()
            self._seen_keys.clear()
            self._keys_by_path.clear()

    def root_bytes(self, root: Path) -> int:
        """PoC: 読むフォルダの大きさの見積もり。"""
        with self._lock:
            return self._root_bytes.get(root, 0)

    def drop_root(self, root: Path) -> None:
        """PoC: 読むフォルダの全てのファイルの結果を破棄する。"""
        with self._lock:
            for key in [key for key, (owner, _) in self._weights.items() if owner == root]:
                self._drop(key)
            self._root_bytes.pop(root, None)
            for group in [group for group in self._seen_keys if group[0] == root]:
                del self._seen_keys[group]

    def _unweigh(self, key: FileKey) -> None:
        before = self._weights.pop(key, None)
        if before is not None and before[0] in self._root_bytes:
            self._root_bytes[before[0]] -= before[1]

    def _drop(self, key: FileKey) -> None:
        """`_files` と `_keys_by_path` から 1 つのキーを捨てる（`_lock` の中で呼ぶ）。"""
        self._files.pop(key, None)
        self._unweigh(key)
        keys = self._keys_by_path.get(key[0])
        if keys is not None:
            keys.discard(key)
            # パスのキーが無くなったら、パスの行ごと捨てる
            if not keys:
                del self._keys_by_path[key[0]]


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
