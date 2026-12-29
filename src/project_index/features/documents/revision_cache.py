"""リビジョンのファイルごとの読み込みの結果と、commit のファイルの一覧のキャッシュ。"""

from __future__ import annotations

import dataclasses
import posixpath
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import CacheUnit
from project_index.features.documents.dates_cache import DateStamps, date_stamps
from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.file_contents import CommitContents
from project_index.features.documents.indexable import is_walked
from project_index.features.documents.loader import collect_files
from project_index.features.documents.parse_build import with_dates
from project_index.features.documents.parse_database import WaitBudget
from project_index.features.documents.parse_reader import ReadItem
from project_index.features.documents.parsed import ParsedFile
from project_index.features.documents.types import Document, LoadProblem
from project_index.features.history.blob import BlobReader
from project_index.features.history.types import SYMLINK_MODE
from project_index.integrations.git import run_git
from project_index.shared.lru import LruDict
from project_index.shared.timeouts import current_timeouts

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger
    from project_index.features.documents.parse_reader import ParseReader, ReadFile
    from project_index.features.documents.parsed import LoadCounts
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable, ServedSource
    from project_index.shared.background import BackgroundGate

# 保持する commit のファイルの一覧の数（超えたら最も前に使用したものから捨てる）
TREE_KEEP = 20

# (repo_root, 配信元の ID, repo_root からのパス, 文書の行の ID, 文書の行の定義のハッシュ)
type _RevisionKey = tuple[Path, str, str, str, str]


@dataclass(frozen=True, slots=True)
class CachedRevisionFile:
    """1 つのファイルの照合の値と、読み込んだ文書。"""

    blob: str
    # 文書が指す本文のファイルの (パス, blob の SHA)。パスの順で、無いファイルの SHA は空
    bodies: tuple[tuple[str, str], ...]
    dates: DateStamps
    parsed: ParsedFile
    # 日時を付けた文書
    documents: list[Document]
    problems: list[LoadProblem]


class RevisionCache:
    """リビジョンのファイルごとに読み込みの結果を持ち、blob か行の定義が変わったファイルのみ読み込む。"""

    def __init__(self, gate: BackgroundGate, ledger: CacheLedger, parses: ParseReader) -> None:
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate
        self.ledger = ledger
        self.parses = parses
        self._lock = threading.Lock()
        self._revision_files: dict[_RevisionKey, CachedRevisionFile] = {}
        # (`repo_root`, 配信元の ID) → `_revision_files` のキー（`_revision_files` と一緒に更新する）
        self._keys_by_group: dict[tuple[Path, str], set[_RevisionKey]] = {}
        # (repo_root, commit) → repo_root からのパス → blob の SHA
        self._trees: LruDict[tuple[Path, str], dict[str, str]] = LruDict(keep=TREE_KEEP)
        # `repo_root` → 書き出さずに commit の blob を読む `git cat-file --batch`
        self._blob_readers: dict[Path, BlobReader] = {}
        # (`repo_root`, 配信元の ID, 解いた commit, 行の定義のハッシュ) → ファイルの収集の結果
        self._collected: dict[tuple[Path, str, str, str], list[str]] = {}

    def blob_reader(self, repo_root: Path) -> BlobReader:
        """リポジトリの blob の読み取りを返却する（無ければ作る）。"""
        with self._lock:
            reader = self._blob_readers.get(repo_root)
            if reader is None:
                reader = self._blob_readers[repo_root] = BlobReader(repo_root)
            return reader

    def commit_files(self, source: ServedSource, commit: str) -> list[str]:
        """commit のファイルのうち、配信元の直下の下にあり、たどるパスに当たるものを配信元の直下からのパスで返却する。"""
        repo_root = source.repo_root or source.root
        prefix = _prefix(source)
        blobs = self._blobs(repo_root, commit)
        # 配信元の直下がリポジトリの直下: 全てのパスがそのまま配信元の直下からのパス
        if not prefix:
            return [path for path in blobs if is_walked(path)]
        head = f"{prefix}/"
        return [
            path.removeprefix(head)
            for path in blobs
            if path.startswith(head) and is_walked(path.removeprefix(head))
        ]

    def load_table(
        self,
        source: ServedSource,
        table: DocumentTable,
        dates: dict[str, FileDates],
        files: Sequence[str],
        commit: str,
        *,
        partial: bool = False,
    ) -> tuple[list[Document], list[LoadProblem], LoadCounts]:
        """リビジョンの 1 つの文書の行のファイルを集め、blob か行の定義が変わったファイルのみを commit の blob から読む。

        `partial` が真なら、`files` は commit の一部のファイルで、収集の結果を保持せず、読まなかったファイルのキャッシュを捨てない。
        """
        repo_root = source.repo_root or source.root
        prefix = _prefix(source)
        blobs = self._blobs(repo_root, commit)
        contents = CommitContents(blobs, prefix, self.blob_reader(repo_root))
        hashed = table_hash(table)
        # commit の一部のファイル: 集めるのみで保持しない（commit 全体の収集の結果を欠けさせない）
        collected = (
            collect_files(source.root, table, files=files)
            if partial
            else self._collected_files(
                (repo_root, source.id, commit, hashed), source.root, table, files
            )
        )
        found: dict[str, CachedRevisionFile] = {}
        pending: dict[str, _RevisionKey] = {}
        seen: dict[str, str] = {}
        # ファイル 1 件ごとの照合を、裏の処理の 1 件にする（要求のスレッドでは何もしない）
        for path in self.gate.each(collected):
            relative = _from_repo(prefix, path)
            if relative not in blobs:
                continue
            seen[path] = relative
            key = (repo_root, source.id, relative, table.id, hashed)
            fresh = self._fresh(key, path, contents, dates)
            if fresh is not None:
                found[path] = fresh
            else:
                pending[path] = key
        files_read, counts = self.parses.read(
            [ReadItem(path, table, hashed) for path in pending],
            contents,
            source_id=source.id,
            wait=WaitBudget(current_timeouts().parse_store_load_sec),
        )
        for (path, key), file in zip(pending.items(), files_read, strict=True):
            found[path] = self._hold(key, _to_cached(path, file, contents, dates))
        # 全てのファイルを読んだ場合のみ、今の commit に無いファイルと、行の定義が変わった結果を捨てる
        if not partial:
            self._discard_revisions((repo_root, source.id), table.id, set(seen.values()), hashed)
        documents = [document for path in seen for document in found[path].documents]
        problems = [problem for path in seen for problem in found[path].problems]
        return documents, problems, counts

    def file_text(self, source: ServedSource, commit: str, path: str) -> str | None:
        """commit の配信元の直下からのパスのファイルを、書き出さずに blob から文字列で返却する。"""
        repo_root = source.repo_root or source.root
        return self.repo_text(repo_root, commit, _from_repo(_prefix(source), path))

    def repo_text(self, repo_root: Path, commit: str, path: str) -> str | None:
        """commit の `repo_root` からのパスのファイルを、書き出さずに blob から文字列で返却する。

        commit に無い・UTF-8 で読めないファイルは `None`。
        """
        blob = self._blobs(repo_root, commit).get(path)
        # commit に無いファイル
        if blob is None:
            return None
        return self.blob_reader(repo_root).read_text(blob)

    def _blobs(self, repo_root: Path, commit: str) -> dict[str, str]:
        """commit のファイルの blob の SHA を、`repo_root` からの相対パスで返却する。"""
        key = (repo_root, commit)
        with self._lock:
            cached = self._trees.get(key)
        if cached is not None:
            return cached
        output = run_git(
            ["-c", "core.quotepath=off", "ls-tree", "-r", "-z", "--full-tree", commit],
            cwd=repo_root,
        )
        text = output if isinstance(output, str) else output.decode("utf-8")
        blobs: dict[str, str] = {}
        links: dict[str, str] = {}
        for entry in text.split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            mode, kind, sha = meta.split(" ")
            # サブモジュール（commit）は持たない
            if kind != "blob":
                continue
            # シンボリックリンクは、リンク先を解いてから持つ
            if mode == SYMLINK_MODE:
                links[path] = sha
                continue
            blobs[path] = sha
        blobs.update(self._link_blobs(repo_root, links, blobs))
        with self._lock:
            for dropped, _ in self._trees.put(key, blobs):
                # 捨てた commit の収集の結果も捨てる
                for collected in [k for k in self._collected if (k[0], k[2]) == dropped]:
                    del self._collected[collected]
        return blobs

    def _link_blobs(
        self, repo_root: Path, links: dict[str, str], blobs: dict[str, str]
    ) -> dict[str, str]:
        """リンク先が同じ commit の通常のファイルのシンボリックリンクを、リンク先の blob で返却する。"""
        if not links:
            return {}
        reader = self.blob_reader(repo_root)
        resolved: dict[str, str] = {}
        for path, sha in links.items():
            target = reader.read_text(sha)
            if target is None:
                continue
            linked = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            # リポジトリの外を指すリンクと、リンク先の無いリンクは持たない（書き出しでも読めない）
            if linked in blobs:
                resolved[path] = blobs[linked]
        return resolved

    def _fresh(
        self,
        key: _RevisionKey,
        path: str,
        contents: CommitContents,
        dates: dict[str, FileDates],
    ) -> CachedRevisionFile | None:
        """blob が変わっていないファイルの結果を、今の日時にして返却する（変わったか保持していなければ `None`）。"""
        with self._lock:
            cached = self._revision_files.get(key)
        if (
            cached is None
            or cached.blob != contents.blobs[key[2]]
            or any((contents.body_sha(body) or "") != sha for body, sha in cached.bodies)
        ):
            return None
        stamps = date_stamps(path, cached.documents, dates)
        if stamps == cached.dates:
            return cached
        # 日時のみが違う: 解析せずに付け直す
        documents = [with_dates(document, dates) for document in cached.documents]
        return self._hold(key, dataclasses.replace(cached, documents=documents, dates=stamps))

    def _hold(self, key: _RevisionKey, cached: CachedRevisionFile) -> CachedRevisionFile:
        """1 つのファイルの結果を保持し、台帳が共有する文書に置き換えた結果を返却する。"""
        with self._lock:
            # 前の結果より先に保持し、内容が変わらない文書を同じオブジェクトのまま残す
            documents = self.ledger.hold(_revision_unit(key[:2]), cached.documents)
            held = dataclasses.replace(cached, documents=documents)
            self._drop(key)
            self._revision_files[key] = held
            self._keys_by_group.setdefault(key[:2], set()).add(key)
        return held

    def _collected_files(
        self,
        key: tuple[Path, str, str, str],
        root: Path,
        table: DocumentTable,
        files: Sequence[str],
    ) -> list[str]:
        """同じ commit と行の定義のファイルの収集の結果を使い回す（無ければ集めて記録する）。"""
        with self._lock:
            collected = self._collected.get(key)
        if collected is None:
            collected = list(collect_files(root, table, files=files))
            with self._lock:
                self._collected[key] = collected
        return collected

    def _discard_revisions(
        self, owner: tuple[Path, str], table_id: str, seen: set[str], hashed: str
    ) -> None:
        """配信元の行のキャッシュのうち、読んだファイルに無いものと行の定義が変わったものを捨てる。"""
        with self._lock:
            for key in [
                key
                for key in self._keys_by_group.get(owner, ())
                if key[3] == table_id and (key[2] not in seen or key[4] != hashed)
            ]:
                self._drop(key)

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの配信元のリビジョンのファイルの結果を全て捨て、合計から減ったバイト数を返却する。"""
        with self._lock:
            return sum(
                self._drop(key)
                for key in list(self._keys_by_group.get((unit.root, unit.source), ()))
            )

    def _drop(self, key: _RevisionKey) -> int:
        """1 つのキーの結果を捨て、合計から減ったバイト数を返却する（`_lock` の中で呼ぶ）。"""
        cached = self._revision_files.pop(key, None)
        if cached is None:
            return 0
        keys = self._keys_by_group[key[:2]]
        keys.discard(key)
        if not keys:
            del self._keys_by_group[key[:2]]
        return self.ledger.release(_revision_unit(key[:2]), cached.documents)


def _revision_unit(group: tuple[Path, str]) -> CacheUnit:
    """(`repo_root`, 配信元の ID) の、リビジョンの文書の単位を返却する。"""
    return CacheUnit(kind="revision", source=group[1], root=group[0])


def _prefix(source: ServedSource) -> str:
    """`repo_root` からの配信元の直下のパスを返却する（直下が同じなら空）。"""
    prefix = source.root.relative_to(source.repo_root or source.root).as_posix()
    return "" if prefix == "." else prefix


def _from_repo(prefix: str, path: str) -> str:
    """配信元の直下からのパスを、`repo_root` からのパスにする。"""
    return f"{prefix}/{path}" if prefix else path


def _to_cached(
    path: str, file: ReadFile, contents: CommitContents, dates: dict[str, FileDates]
) -> CachedRevisionFile:
    """読み込んだファイルに日時を付け、照合の値と一緒にする。"""
    documents = [with_dates(document, dates) for document in file.documents]
    return CachedRevisionFile(
        blob=contents.sha(path),
        bodies=tuple((body, contents.body_sha(body) or "") for body in file.parsed.body_paths()),
        dates=date_stamps(path, documents, dates),
        parsed=file.parsed,
        documents=documents,
        problems=file.problems,
    )
