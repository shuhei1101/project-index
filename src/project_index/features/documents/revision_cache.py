"""リビジョンのファイルごとの読み込みの結果と、commit のファイルの一覧のキャッシュ。"""

from __future__ import annotations

import functools
import posixpath
import threading
from typing import TYPE_CHECKING

from project_index.features.documents.budget import documents_weight
from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.indexable import is_walked
from project_index.features.documents.loader import collect_files, documents_from_text, load_file
from project_index.features.documents.types import LoadProblem
from project_index.features.history.blob import BlobReader
from project_index.integrations.git import run_git
from project_index.shared.lru import LruDict

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from project_index.features.documents.types import Document
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable, ServedSource
    from project_index.shared.background import BackgroundGate

# 保持する commit のファイルの一覧の数（超えたら最も前に使用したものから捨てる）
TREE_KEEP = 20
# `git ls-tree` のシンボリックリンクのモード
_SYMLINK_MODE = "120000"

type _BodyBlobs = tuple[tuple[str, str], ...]
type _DateStamps = tuple[tuple[str, FileDates | None], ...]
# (repo_root, 配信元の ID, repo_root からのパス, 文書の行の ID, 文書の行の定義のハッシュ)
type _RevisionKey = tuple[Path, str, str, str, str]
type _CachedRevisionFile = tuple[str, _BodyBlobs, _DateStamps, list[Document], list[LoadProblem]]


class RevisionCache:
    """リビジョンのファイルごとに読み込みの結果を持ち、blob・日時・行の定義が変わったファイルだけ読み直す。"""

    def __init__(self, gate: BackgroundGate) -> None:
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate
        self._lock = threading.Lock()
        self._revision_files: dict[_RevisionKey, _CachedRevisionFile] = {}
        # PoC: キーごとの大きさと、(repo_root, 配信元の ID) ごとの大きさの見積もり
        self._weights: dict[_RevisionKey, int] = {}
        self._group_bytes: dict[tuple[Path, str], int] = {}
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
        prefix = source.root.relative_to(repo_root).as_posix()
        blobs = self._blobs(repo_root, commit)
        # 配信元の直下がリポジトリの直下: 全てのパスがそのまま配信元の直下からのパス
        if prefix == ".":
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
        root: Path,
        table: DocumentTable,
        dates: dict[str, FileDates],
        files: Sequence[str],
        commit: str,
        reader: BlobReader | None = None,
        *,
        partial: bool = False,
    ) -> tuple[list[Document], list[LoadProblem]]:
        """リビジョンの 1 つの文書の行のファイルを集め、blob・日時・行の定義が変わったファイルだけ読む。

        `reader` があれば、書き出しを読まずに commit の blob の内容から読む。
        `partial` が真なら、`files` は commit の一部のファイルで、収集の結果を保持せず、読まなかったファイルのキャッシュを捨てない。
        """
        repo_root = source.repo_root or source.root
        prefix = source.root.relative_to(repo_root).as_posix()
        blobs = self._blobs(repo_root, commit)
        hashed = table_hash(table)

        def from_repo(path: str) -> str:
            return path if prefix == "." else f"{prefix}/{path}"

        def body_blobs(found: Sequence[Document]) -> _BodyBlobs:
            paths = sorted({d.body_path for d in found if d.body_path is not None})
            return tuple((path, blobs.get(from_repo(path), "")) for path in paths)

        def load(path: str, blob: str) -> tuple[list[Document], list[LoadProblem]]:
            """書き出しを読む / 書き出さずに commit の blob の内容から読む。"""
            if reader is None:
                return load_file(root, path, table, source_id=source.id, dates=dates)
            return _documents_from_blob(
                reader,
                blob,
                _body_reader(reader, blobs, from_repo),
                root,
                path,
                table,
                source_id=source.id,
                dates=dates,
            )

        documents: list[Document] = []
        problems: list[LoadProblem] = []
        seen: set[str] = set()
        # commit の一部のファイル: 集めるのみで保持しない（commit 全体の収集の結果を欠けさせない）
        collected = (
            collect_files(root, table, files=files)
            if partial
            else self._collected_files((repo_root, source.id, commit, hashed), root, table, files)
        )
        # ファイル 1 件ごとの照合と読み込みを、裏の処理の 1 件にする（要求のスレッドでは何もしない）
        for path in self.gate.each(collected):
            relative = from_repo(path)
            blob = blobs.get(relative)
            if blob is None:
                continue
            seen.add(relative)
            found, issues = self._read_revision(
                (repo_root, source.id, relative, table.id, hashed),
                blob,
                body_blobs,
                functools.partial(_date_stamps, path, dates=dates),
                functools.partial(load, path, blob),
            )
            documents.extend(found)
            problems.extend(issues)
        # 全てのファイルを読んだ場合のみ、今の commit に無いファイルと、行の定義が変わった結果を捨てる
        self._discard_revisions((repo_root, source.id), table.id, seen, hashed, partial=partial)
        return documents, problems

    def file_text(self, source: ServedSource, commit: str, path: str) -> str | None:
        """commit の配信元の直下からのパスのファイルを、書き出さずに blob から文字列で返却する。"""
        repo_root = source.repo_root or source.root
        prefix = source.root.relative_to(repo_root).as_posix()
        return self.repo_text(repo_root, commit, path if prefix == "." else f"{prefix}/{path}")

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
            if mode == _SYMLINK_MODE:
                links[path] = sha
                continue
            blobs[path] = sha
        blobs.update(self._link_blobs(repo_root, links, blobs))
        with self._lock:
            for dropped in self._trees.put(key, blobs):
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

    def _read_revision(
        self,
        key: _RevisionKey,
        blob: str,
        body_blobs: Callable[[Sequence[Document]], _BodyBlobs],
        stamps: Callable[[Sequence[Document]], _DateStamps],
        load: Callable[[], tuple[list[Document], list[LoadProblem]]],
    ) -> tuple[list[Document], list[LoadProblem]]:
        """キャッシュが新しければキャッシュを、古ければファイルを再読み込みしてキャッシュする。"""
        with self._lock:
            cached = self._revision_files.get(key)
        if cached is not None and _revision_fresh(
            cached, blob, body_blobs(cached[3]), stamps(cached[3])
        ):
            return cached[3], cached[4]
        found, issues = load()
        weight = documents_weight(found)
        with self._lock:
            self._unweigh(key)
            self._weights[key] = weight
            self._group_bytes[key[:2]] = self._group_bytes.get(key[:2], 0) + weight
            self._revision_files[key] = (blob, body_blobs(found), stamps(found), found, issues)
        return found, issues

    def _unweigh(self, key: _RevisionKey) -> None:
        self._group_bytes[key[:2]] = self._group_bytes.get(key[:2], 0) - self._weights.pop(key, 0)

    def group_bytes(self, group: tuple[Path, str]) -> int:
        """PoC: 配信元のリビジョンの大きさの見積もり。"""
        with self._lock:
            return self._group_bytes.get(group, 0)

    def held(self, group: tuple[Path, str]) -> set[int]:
        """PoC: ファイルごとの結果が持つ文書の `id`。"""
        with self._lock:
            return {
                id(d) for k, v in self._revision_files.items() if k[:2] == group for d in v[3]
            }

    def drop_group(self, group: tuple[Path, str]) -> None:
        """PoC: 配信元のリビジョンのファイルの結果と収集の結果を破棄する。"""
        with self._lock:
            for key in [key for key in self._revision_files if key[:2] == group]:
                del self._revision_files[key]
                self._unweigh(key)
            for collected in [k for k in self._collected if k[:2] == group]:
                del self._collected[collected]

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
        self,
        owner: tuple[Path, str],
        table_id: str,
        seen: set[str],
        hashed: str,
        *,
        partial: bool = False,
    ) -> None:
        """配信元の行のキャッシュのうち、読んだファイルに無いものと行の定義が変わったものを捨てる。

        `partial` が真なら（commit の一部のファイルを読んだ）、読まなかったファイルの結果を残すため何もしない。
        """
        if partial:
            return
        with self._lock:
            for key in [
                key
                for key in self._revision_files
                if key[:2] == owner
                and key[3] == table_id
                and (key[2] not in seen or key[4] != hashed)
            ]:
                del self._revision_files[key]
                self._unweigh(key)


def _revision_fresh(
    cached: _CachedRevisionFile, blob: str, bodies: _BodyBlobs, stamps: _DateStamps
) -> bool:
    """リビジョンのファイルのキャッシュが、blob・本文の blob・日時とも変わらず、本文のファイルの欠けも無いか。"""
    return (
        cached[0] == blob
        and not any(issue.reason == "missing_body_file" for issue in cached[4])
        and cached[1] == bodies
        and cached[2] == stamps
    )


def _date_stamps(
    path: str, documents: Sequence[Document], dates: dict[str, FileDates]
) -> _DateStamps:
    """ファイルと、文書が指す本文のファイルの (パス, 日時) を、パスの順に返却する。"""
    paths = {path} | {d.body_path for d in documents if d.body_path is not None}
    return tuple((item, dates.get(item)) for item in sorted(paths))


def _body_reader(
    reader: BlobReader, blobs: dict[str, str], from_repo: Callable[[str], str]
) -> Callable[[str], str | None]:
    """本文のファイルを同じ commit の blob から読む関数を返却する（無い・UTF-8 で読めないなら `None`）。"""

    def read(path: str) -> str | None:
        blob = blobs.get(from_repo(path))
        return None if blob is None else reader.read_text(blob)

    return read


def _documents_from_blob(
    reader: BlobReader,
    blob: str,
    read_body: Callable[[str], str | None],
    root: Path,
    path: str,
    table: DocumentTable,
    *,
    source_id: str,
    dates: dict[str, FileDates],
) -> tuple[list[Document], list[LoadProblem]]:
    """commit のファイルの blob の内容を、文書の行に従って 1 件以上の文書にする。"""
    text = reader.read_text(blob)
    # UTF-8 で読めない: ファイルの読み込みと同じく読めないファイルにする
    if text is None:
        return [], [LoadProblem(path=path, reason="unreadable", detail="UTF-8 で読めません")]
    return documents_from_text(
        text, root, path, table, source_id=source_id, dates=dates, read_body=read_body
    )
