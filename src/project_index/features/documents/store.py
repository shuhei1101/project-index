"""文書のキャッシュと ID の引き当て。"""

from __future__ import annotations

import functools
import logging
import os
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.documents.budget import CacheBudget
from project_index.features.documents.dates_cache import FileDatesCache
from project_index.features.documents.file_cache import FileCache, table_hash
from project_index.features.documents.indexable import walk_files
from project_index.features.documents.pages import find_page, not_found_error
from project_index.features.documents.pool import ENABLED as SHARE
from project_index.features.documents.revision_cache import RevisionCache
from project_index.features.documents.revision_loads import RevisionLoads
from project_index.features.documents.revision_pages import find_revision_page
from project_index.features.documents.schema import records_item_schema
from project_index.features.documents.schema_cache import SchemaCache
from project_index.features.documents.sqlite_documents import (
    sqlite_row_documents,
    with_sqlite_rows,
)
from project_index.features.documents.sqlite_rows import SqliteRowCache
from project_index.features.documents.types import Document, LoadProblem, LoadResult
from project_index.features.documents.worktree_walks import WorktreeWalks
from project_index.features.history.query import commit_date, resolve_ref
from project_index.features.sources.config_rows import columns_schema
from project_index.shared.background import BackgroundGate

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.file_cache import FileKey
    from project_index.features.documents.revision_loads import RevisionLoad
    from project_index.features.history.blob import BlobReader
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject

logger = logging.getLogger(__name__)


class DocumentStore:
    """読む場所ごとに文書を集め、ファイルごとに結果をキャッシュする。"""

    def __init__(self, snapshots: SnapshotStore, *, gate: BackgroundGate | None = None) -> None:
        self.snapshots = snapshots
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate if gate is not None else BackgroundGate()
        self._file_cache = FileCache(self.gate)
        self._revision_cache = RevisionCache(self.gate)
        self._schema_cache = SchemaCache()
        self._dates_cache = FileDatesCache()
        self._worktree_walks = WorktreeWalks()
        self._revision_loads = RevisionLoads()
        # SQLite の表の行のキャッシュ（配信元の ID をキーに含み、ワークツリー・リビジョンごとに分けない）
        self._sqlite_rows = SqliteRowCache()
        # PoC: 環境変数があるときだけ、全体の上限で破棄する
        limit = os.environ.get("PI_POC_CACHE_MB")
        self._group_sizes: dict[tuple[Path, str], tuple[tuple[int, int | None], int]] = {}
        self.budget = None if limit is None else CacheBudget(int(limit) * 1024 * 1024)

    def read_root(self, target: Target) -> Path:
        """読むフォルダを決める（`ref` があればリビジョンを書き出す）。"""
        if target.ref is None:
            return target.base
        return self._revision_root(target, self._commit_of(target))

    def blob_reader(self, target: Target) -> BlobReader:
        """読み取りの場所の配信元のリポジトリの blob の読み取りを返却する（文書の一覧と共有する）。"""
        source = target.source
        return self._revision_cache.blob_reader(source.repo_root or source.root)

    def location(self, target: Target, document: Document) -> str | None:
        """文書のファイルの絶対パスを返却する（リビジョンを読んだ文書は `None`）。"""
        if target.ref is not None:
            return None
        return str(self.read_root(target) / (document.body_path or document.path))

    def file_text(self, target: Target, path: str) -> str | None:
        """読む場所のファイルの内容を UTF-8 の文字列で返却する（`ref` があれば書き出さずに blob から）。"""
        if target.ref is not None:
            return self._revision_cache.file_text(target.source, self._commit_of(target), path)
        try:
            return (target.base / path).read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return None

    def file_updated(self, target: Target, path: str) -> datetime | None:
        """Git の配信元で、読む場所のリビジョンでファイルを最後に変えた commit の日時を返却する（作業ツリーを stat しない）。"""
        revision = None if target.ref is None else self._commit_of(target)
        # リビジョン: そのファイルのみの日時（全履歴の日時を計算しない）。作業ツリー: 全てのファイルの日時
        dates = (
            self._dates_cache.dates(target, None)
            if revision is None
            else self._dates_cache.path_dates(target, revision, [path])
        ).get(path)
        # そのリビジョンでファイルの日時がある: 最後に変えた commit の日時
        if dates is not None:
            return dates.updated
        # リビジョンを指している: そのリビジョンの commit の日時
        if revision is not None:
            source = target.source
            return commit_date(source.repo_root or source.root, revision)
        # 作業ツリーを読む場所で日時が無い（Git の管理外）: 呼び出し元がファイルの更新日時にする
        return None

    def load(
        self,
        target: Target,
        *,
        kinds: Sequence[str] | None = None,
        files: Sequence[str] | None = None,
        from_blobs: bool = False,
    ) -> LoadResult:
        """読む場所の文書を、文書の行ごとに集めて返却する。

        `files` は呼び出し元が読むフォルダを `walk_files` でたどったパス。
        無ければここで 1 回だけたどり、行ごとにたどり直さない。
        `from_blobs` は、`ref` のある読む場所を書き出さずに commit の blob から読む（`files` を渡したときは使わない）。
        """
        revision = None if target.ref is None else self._commit_of(target)
        all_tables = self._tables(target, kinds)
        # SQLite の表の行はファイルを集めず、読む場所によらず今の行を後でつなぐ
        tables = [table for table in all_tables if table.sqlite is None]
        sqlite_tables = [table for table in all_tables if table.sqlite is not None]
        # リビジョンを丸ごと読む: 同じ commit と行の定義の読み込みの結果があれば照合せずに返す
        if revision is not None and files is None:
            result = self._revision_load_of(target, revision, tables, from_blobs=from_blobs).result
        else:
            result = self._load_uncached(
                target, tables, revision, files=files, from_blobs=from_blobs
            )
        if self.budget is not None:
            self._account(target, revision)
        if not sqlite_tables:
            return result
        return with_sqlite_rows(self._sqlite_rows, target.source, result, sqlite_tables)

    def _account(self, target: Target, revision: str | None) -> None:
        """PoC: 読んだ単位の大きさを更新し、上限を超えた分を破棄する。"""
        budget = self.budget
        assert budget is not None
        for key, size in self._dates_cache.sizes().items():
            if not budget.has(("dates", key), size):
                budget.touch(("dates", key), size, functools.partial(self._dates_cache.drop, key))
        if revision is None:
            root = target.base

            def drop_root() -> None:
                self._file_cache.drop_root(root)
                self._worktree_walks.drop(root)

            budget.touch(("worktree", root), self._file_cache.root_bytes(root), drop_root)
            return
        source = target.source
        group = (source.repo_root or source.root, source.id)

        def drop_group() -> None:
            self._revision_loads.drop_group(group)
            self._revision_cache.drop_group(group)

        # 共有する変種は、生きている文書の合計を文書の記録が持つため、単位ごとに数えない
        if SHARE:
            budget.touch(("revision", group), 0, drop_group)
            return
        stamp = (self._revision_cache.group_bytes(group), self._revision_loads.versions.get(group))
        known = self._group_sizes.get(group)
        # 保持する結果が変わったときだけ、共有されていない文書を数え直す
        if known is None or known[0] != stamp:
            known = (stamp, stamp[0] + self._orphans(group))
            self._group_sizes[group] = known
        budget.touch(("revision", group), known[1], drop_group)

    def _orphans(self, group: tuple[Path, str]) -> int:
        held = self._revision_cache.held(group)
        return self._revision_loads.orphan_bytes(group, held)

    def sqlite_documents(
        self, target: Target, tables: Sequence[DocumentTable]
    ) -> tuple[list[Document], list[LoadProblem]]:
        """SQLite の表を指す行の文書と、開けない理由などの読めなかったファイルを返却する。"""
        return sqlite_row_documents(self._sqlite_rows, target.source, tables)

    def get(
        self, target: Target, ids: Sequence[str], *, kinds: Sequence[str] | None = None
    ) -> list[Document]:
        """ID の並びの順に文書を返却する。"""
        by_id = {document.id: document for document in self.load(target, kinds=kinds).documents}
        missing = [document_id for document_id in ids if document_id not in by_id]
        if missing:
            raise not_found_error(target.source.id, missing, list(by_id))
        return [by_id[document_id] for document_id in ids]

    def schema(self, target: Target, kind: str) -> YamlObject:
        """読む場所に合わせた種類のスキーマを返却する。"""
        source = target.source
        table = source.table(kind)
        # SQLite の表の行: 列の説明から作ったスキーマ
        if table.sqlite is not None:
            return columns_schema(table)
        # 起動時のスキーマを使う: クローン本体を読むときと、ほかの配信元のリビジョンを指す行
        if (target.ref is None and target.worktree is None) or not isinstance(
            table.schema_path, str
        ):
            return self._schema_cache.startup_schema(source, table)
        startup = source.schemas.get(kind, {})
        # スキーマは設定ファイルのフォルダからの相対パスなので、root からの相対パスにして読む
        schema_path = source.config_path(table.schema_path)
        base = source.root / schema_path
        if target.ref is not None:
            repo_root = source.repo_root or source.root
            commit = self._commit_of(target)
            relative = (source.root.relative_to(repo_root) / schema_path).as_posix()
            return self._schema_cache.revision_schema(
                (repo_root, commit, relative),
                PurePosixPath(relative),
                startup,
                base,
                read=functools.partial(self._revision_cache.repo_text, repo_root, commit),
            )
        resolved = self._schema_cache.file_schema(self.read_root(target) / schema_path)
        # ファイルが無い・読めない: 起動時のスキーマ
        if resolved is None:
            return self._schema_cache.startup_schema(source, table)
        return resolved

    def row_schema(self, target: Target, kind: str) -> YamlObject:
        """文書 1 件の内容に当てるスキーマを返却する（`records` を持つ行は 1 行のスキーマ）。"""
        schema = self.schema(target, kind)
        records = target.source.table(kind).records
        # ファイル 1 つが 1 文書の行: 種類のスキーマをそのまま当てる
        if records is None:
            return schema
        # records の行: 要素 1 つのスキーマ。取り出せなければ何も当てない
        item = records_item_schema(schema, records)
        if item is None:
            return {}
        # 要素の中に残った `#/$defs/...` の参照先を辿れるよう、最上位の `$defs` を残す
        defs = schema.get("$defs")
        return {**item, "$defs": defs} if defs is not None else item

    def find_page(self, target: Target, page: str, *, doc_id: str | None = None) -> Document | None:
        """読む場所の文書から、文書のページのパスに当たる文書を返却する。"""
        # Git のリビジョン: 保持した読み込みの結果の索引で引き、全ての文書を照合しない
        if target.ref is not None:
            tables = self._tables(target, None)
            file_tables = [table for table in tables if table.sqlite is None]
            found = self._find_revision_file_page(target, file_tables, page, doc_id)
            if found is not None:
                return found
            # SQLite の表の行: 今の行から引く
            rows, _ = self.sqlite_documents(
                target, [table for table in tables if table.sqlite is not None]
            )
            return find_page(rows, page, doc_id=doc_id)
        # ワークツリー・Git の管理外: 読み込んだ文書を順に照合する
        return find_page(self.load(target).documents, page, doc_id=doc_id)

    def has_worktree(self, target: Target) -> bool:
        """読む場所のワークツリーを一度でも読み込み終えたかを返却する（ファイルの `stat` をしない）。"""
        return self._worktree_walks.has(target.base)

    def invalidate(self, paths: Iterable[Path]) -> None:
        """書き込んだファイルのキャッシュを捨てる。"""
        targets = set(paths)
        self._file_cache.invalidate(targets)
        self._schema_cache.invalidate(targets)

    def clear(self) -> None:
        """全てのキャッシュを捨てる。"""
        self._file_cache.clear()
        self._schema_cache.clear()
        self._dates_cache.clear()
        self._worktree_walks.clear()

    def _find_revision_file_page(
        self, target: Target, tables: list[DocumentTable], page: str, doc_id: str | None
    ) -> Document | None:
        """Git のリビジョンのファイルの行から、commit を書き出さずに文書のページの文書を引く。"""
        source = target.source
        commit = self._commit_of(target)
        group = (source.repo_root or source.root, source.id)
        key = (commit, tuple(table_hash(table) for table in tables))
        # 保持した読み込みの結果がある: その索引で引く
        loaded = self._revision_loads.peek(group, key)
        if loaded is not None:
            return loaded.find_page(page, doc_id=doc_id)
        # 保持していない: 候補のファイルのみを blob から読み込んで引く（全文書を読み込まない）
        dates_of = functools.partial(self._dates_cache.path_dates, target, commit)
        found = find_revision_page(
            self._revision_cache, source, commit, tables, dates_of, page, doc_id=doc_id
        )
        if found is not None:
            return found
        # 候補に無い: 全文書を blob から読み込んで、文書が無いことを確かめる
        loaded = self._revision_load_of(target, commit, tables, from_blobs=True)
        return loaded.find_page(page, doc_id=doc_id)

    def _commit_of(self, target: Target) -> str:
        """`ref` を持つ読む場所の commit を返却する（`commit` が無いときだけ解く）。"""
        if target.commit is not None:
            return target.commit
        if target.ref is None:
            msg = "読む場所に ref がありません"
            raise RuntimeError(msg)
        source = target.source
        repo_root = source.repo_root or source.root
        return resolve_ref(repo_root, target.ref, date_base=source.config.default_ref).commit

    def _revision_root(self, target: Target, commit: str) -> Path:
        """commit を書き出したフォルダの下の、配信元の直下を返却する。"""
        source = target.source
        repo_root = source.repo_root or source.root
        checkout = self.snapshots.checkout(repo_root, commit)
        return checkout / source.root.relative_to(repo_root)

    def _tables(self, target: Target, kinds: Sequence[str] | None) -> list[DocumentTable]:
        """読む文書の行を決める。"""
        source = target.source
        if kinds is not None:
            return [source.table(kind) for kind in kinds]
        return [row for row in source.config.documents if row.enabled]

    def _revision_load_of(
        self,
        target: Target,
        revision: str,
        tables: list[DocumentTable],
        *,
        from_blobs: bool = False,
    ) -> RevisionLoad:
        """リビジョンの読み込みの結果を、保持したものから返却し、無ければ読み込んで保持する。"""
        source = target.source
        return self._revision_loads.get(
            (source.repo_root or source.root, source.id),
            (revision, tuple(table_hash(table) for table in tables)),
            lambda: self._load_uncached(
                target, tables, revision, files=None, from_blobs=from_blobs
            ),
        )

    def _load_uncached(
        self,
        target: Target,
        tables: list[DocumentTable],
        revision: str | None,
        *,
        files: Sequence[str] | None,
        from_blobs: bool,
    ) -> LoadResult:
        """読む場所の文書を、保持した結果を使わずに文書の行ごとに集める。"""
        # 書き出さずに読む: commit のファイルの一覧から、たどるパスを選んで blob を読む
        if revision is not None and from_blobs and files is None:
            source = target.source
            reader = self._revision_cache.blob_reader(source.repo_root or source.root)
            commit_files = self._revision_cache.commit_files(source, revision)
            return self._load_walked(
                target, source.root, tables, revision, commit_files, reader=reader
            )
        root = target.base if revision is None else self._revision_root(target, revision)
        # ワークツリーを読む: ワークツリーごとの排他の中で、たどった結果を使い回す
        if revision is None and target.worktree is not None and files is None:
            return self._worktree_walks.load(
                target.source.id,
                root,
                tables,
                functools.partial(self._load_walked, target, root, tables, None),
            )
        return self._load_walked(target, root, tables, revision, files)

    def _load_walked(
        self,
        target: Target,
        root: Path,
        tables: list[DocumentTable],
        revision: str | None,
        files: Sequence[str] | None,
        collected: dict[str, list[str]] | None = None,
        *,
        reader: BlobReader | None = None,
    ) -> LoadResult:
        """読むフォルダのファイルから、文書の行ごとに文書を集める（`reader` があれば commit の blob から読む）。"""
        dates = self._dates_cache.dates(target, revision)
        walked = list(walk_files(root)) if files is None else files
        documents: list[Document] = []
        problems: list[LoadProblem] = []
        kind_ids = {table.id for table in tables}
        seen_keys: set[FileKey] = set()
        for table in tables:
            if revision is None:
                found, issues, seen = self._file_cache.load_table(
                    root,
                    table,
                    target.source.id,
                    dates,
                    walked,
                    None if collected is None else collected[table.id],
                )
                seen_keys |= seen
            else:
                found, issues = self._revision_cache.load_table(
                    target.source, root, table, dates, walked, revision, reader
                )
            documents.extend(found)
            problems.extend(issues)
        # 削除されたファイルのキャッシュを捨てる
        self._file_cache.discard(root, kind_ids, seen_keys)
        duplicates: list[Document] = []
        unique = _unique(documents, problems, duplicates)
        problems.sort(key=lambda problem: problem.path)
        for problem in problems:
            logger.debug("%s: %s: %s", target.source.id, problem.path, problem.reason)
        return LoadResult(documents=unique, problems=problems, duplicates=duplicates)


def _unique(
    documents: list[Document], problems: list[LoadProblem], duplicates: list[Document]
) -> list[Document]:
    """ID が先の文書と重なる文書を除き、重なりを `problems` に、除いた文書を `duplicates` に足す。"""
    first: dict[str, Document] = {}
    unique: list[Document] = []
    for document in documents:
        earlier = first.get(document.id)
        if earlier is None:
            first[document.id] = document
            unique.append(document)
            continue
        problems.append(
            LoadProblem(
                path=document.path,
                reason="duplicate_id",
                detail=f"ID {document.id} は先の文書（{earlier.path}）と重なります",
            )
        )
        duplicates.append(document)
    return unique
