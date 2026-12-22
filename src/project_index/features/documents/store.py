"""文書のキャッシュと ID の引き当て。"""

from __future__ import annotations

import functools
import logging
import sys
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.documents.document_caches import DocumentCaches
from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.file_contents import WorktreeContents
from project_index.features.documents.indexable import walk_files
from project_index.features.documents.load_results import to_result
from project_index.features.documents.pages import find_page, not_found_error
from project_index.features.documents.parse_database import WaitBudget
from project_index.features.documents.parse_reader import ReadItem, log_load
from project_index.features.documents.parsed import LoadCounts
from project_index.features.documents.revision_pages import find_revision_page
from project_index.features.documents.schema import records_item_schema
from project_index.features.documents.sqlite_documents import (
    sqlite_row_documents,
    with_sqlite_rows,
)
from project_index.features.history.query import commit_date, resolve_ref
from project_index.features.sources.config_rows import columns_schema
from project_index.shared.background import BackgroundGate

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence
    from datetime import datetime
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.parse_store import ParseStore
    from project_index.features.documents.revision_loads import RevisionLoad
    from project_index.features.documents.types import Document, LoadProblem, LoadResult
    from project_index.features.history.blob import BlobReader
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject

logger = logging.getLogger(__name__)


class DocumentStore:
    """読む場所ごとに文書を集め、ファイルごとに結果をキャッシュする。"""

    def __init__(
        self,
        snapshots: SnapshotStore,
        *,
        gate: BackgroundGate | None = None,
        cache_max_bytes: int = sys.maxsize,
        parse_store: ParseStore | None = None,
        parse_store_max_bytes: int = sys.maxsize,
    ) -> None:
        self.snapshots = snapshots
        # 裏の検査が読むとき、要求の応答中はファイル 1 件ごとに休ませる関所
        self.gate = gate if gate is not None else BackgroundGate()
        self.caches = DocumentCaches(
            self.gate,
            max_bytes=cache_max_bytes,
            parse_store=parse_store,
            parse_store_max_bytes=parse_store_max_bytes,
        )
        # 読み込みを記録した (配信元の ID, 読むフォルダ)。初めての読み込みかの判定に使用する
        self._seen_folders: set[tuple[str, Path]] = set()

    def read_root(self, target: Target) -> Path:
        """読むフォルダを決める（`ref` があればリビジョンを書き出す）。"""
        if target.ref is None:
            return target.base
        return self._revision_root(target, self._commit_of(target))

    def blob_reader(self, target: Target) -> BlobReader:
        """読み取りの場所の配信元のリポジトリの blob の読み取りを返却する（文書の一覧と共有する）。"""
        source = target.source
        return self.caches.revisions.blob_reader(source.repo_root or source.root)

    def location(self, target: Target, document: Document) -> str | None:
        """文書のファイルの絶対パスを返却する（リビジョンを読んだ文書は `None`）。"""
        if target.ref is not None:
            return None
        return str(self.read_root(target) / (document.body_path or document.path))

    def file_text(self, target: Target, path: str) -> str | None:
        """読む場所のファイルの内容を UTF-8 の文字列で返却する（`ref` があれば書き出さずに blob から）。"""
        if target.ref is not None:
            return self.caches.revisions.file_text(target.source, self._commit_of(target), path)
        try:
            return (target.base / path).read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return None

    def file_updated(self, target: Target, path: str) -> datetime | None:
        """Git の配信元で、読む場所のリビジョンでファイルを最後に変えた commit の日時を返却する（作業ツリーを stat しない）。"""
        revision = None if target.ref is None else self._commit_of(target)
        # リビジョン: そのファイルのみの日時（全履歴の日時を計算しない）。作業ツリー: 全てのファイルの日時
        dates = (
            self.caches.dates.dates(target, None)
            if revision is None
            else self.caches.dates.path_dates(target, revision, [path])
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
    ) -> LoadResult:
        """読む場所の文書を、文書の行ごとに集めて返却する。

        `files` は呼び出し元が読むフォルダを `walk_files` でたどったパス。
        無ければここで 1 回だけたどり、行ごとにたどり直さない。
        `ref` のある読む場所は、状態のフォルダへ書き出さずに commit の blob から読む。
        """
        revision = None if target.ref is None else self._commit_of(target)
        all_tables = self._tables(target, kinds)
        # SQLite の表の行はファイルを集めず、読む場所によらず今の行を後でつなぐ
        tables = [table for table in all_tables if table.sqlite is None]
        sqlite_tables = [table for table in all_tables if table.sqlite is not None]
        # リビジョンを丸ごと読む: 同じ commit と行の定義の読み込みの結果があれば照合せずに返す
        if revision is not None and files is None:
            result = self._revision_load_of(target, revision, tables).result
        elif revision is not None:
            result = self._load_revision(target, tables, revision, files)
        else:
            result = self._load_worktree(target, tables, files)
        if sqlite_tables:
            result = with_sqlite_rows(self.caches.sqlite_rows, target.source, result, sqlite_tables)
        self.caches.use(target)
        return result

    def sqlite_documents(
        self, target: Target, tables: Sequence[DocumentTable]
    ) -> tuple[list[Document], list[LoadProblem]]:
        """SQLite の表を指す行の文書と、開けない理由などの読めなかったファイルを返却する。"""
        return sqlite_row_documents(self.caches.sqlite_rows, target.source, tables)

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
            return self.caches.schemas.startup_schema(source, table)
        startup = source.schemas.get(kind, {})
        # スキーマは設定ファイルのフォルダからの相対パスなので、root からの相対パスにして読む
        schema_path = source.config_path(table.schema_path)
        base = source.root / schema_path
        if target.ref is not None:
            repo_root = source.repo_root or source.root
            commit = self._commit_of(target)
            relative = (source.root.relative_to(repo_root) / schema_path).as_posix()
            return self.caches.schemas.revision_schema(
                (repo_root, commit, relative),
                PurePosixPath(relative),
                startup,
                base,
                read=functools.partial(self.caches.revisions.repo_text, repo_root, commit),
            )
        resolved = self.caches.schemas.file_schema(self.read_root(target) / schema_path)
        # ファイルが無い・読めない: 起動時のスキーマ
        if resolved is None:
            return self.caches.schemas.startup_schema(source, table)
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
            found = self._find_ref_page(target, page, doc_id)
            self.caches.use(target)
            return found
        # ワークツリー・Git の管理外: 読み込んだ文書を順に照合する
        return find_page(self.load(target).documents, page, doc_id=doc_id)

    def has_worktree(self, target: Target) -> bool:
        """読む場所のワークツリーを一度でも読み込み終えたかを返却する（ファイルの `stat` をしない）。"""
        return self.caches.worktree_walks.has(target.base)

    def invalidate(self, paths: Iterable[Path]) -> None:
        """書き込んだファイルのキャッシュを捨てる。"""
        self.caches.invalidate(set(paths))

    def register(self, target: Target, paths: Sequence[Path], *, wait_sec: float) -> None:
        """書き込んだファイルを読み直して解析し、解析結果を保存先に登録する（例外は呼び出し元に送らない）。"""
        root = target.base
        try:
            # 削除したファイル・配信元の外のファイルは登録しない
            files = [path for path in paths if path.is_relative_to(root) and path.is_file()]
            relatives = [path.relative_to(root).as_posix() for path in files]
            items = [
                ReadItem(relative, table, table_hash(table))
                for table in self._tables(target, None)
                for relative in relatives
                if table.sqlite is None and table.matches(relative)
            ]
            if items:
                self.caches.parses.read(
                    items,
                    WorktreeContents(root, use_index=False),
                    source_id=target.source.id,
                    wait=WaitBudget(wait_sec),
                    defer=False,
                )
        except Exception:
            # ファイルの書き込みは終わっているため、登録の失敗で書き込みを失敗にしない
            logger.exception("書き込んだファイルの解析結果を登録できなかった")

    def clear(self) -> None:
        """全てのキャッシュを捨てる。"""
        self.caches.clear()

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元の分を残し、ほかの配信元のキャッシュを捨てる。"""
        self.caches.retain_sources(kept)

    def _find_ref_page(self, target: Target, page: str, doc_id: str | None) -> Document | None:
        """Git のリビジョンの文書のページの文書を、ファイルの行、SQLite の表の行の順に引く。"""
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

    def _find_revision_file_page(
        self, target: Target, tables: list[DocumentTable], page: str, doc_id: str | None
    ) -> Document | None:
        """Git のリビジョンのファイルの行から、commit を書き出さずに文書のページの文書を引く。"""
        source = target.source
        commit = self._commit_of(target)
        group = (source.repo_root or source.root, source.id)
        key = (commit, tuple(table_hash(table) for table in tables))
        # 保持した読み込みの結果がある: その索引で引く
        loaded = self.caches.revision_loads.peek(group, key)
        if loaded is not None:
            return loaded.find_page(page, doc_id=doc_id)
        # 保持していない: 候補のファイルのみを blob から読み込んで引く（全文書を読み込まない）
        dates_of = functools.partial(self.caches.dates.path_dates, target, commit)
        found = find_revision_page(
            self.caches.revisions, source, commit, tables, dates_of, page, doc_id=doc_id
        )
        if found is not None:
            return found
        # 候補に無い: 全文書を blob から読み込んで、文書が無いことを確かめる
        loaded = self._revision_load_of(target, commit, tables)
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
        self, target: Target, revision: str, tables: list[DocumentTable]
    ) -> RevisionLoad:
        """リビジョンの読み込みの結果を、保持したものから返却し、無ければ読み込んで保持する。"""
        source = target.source
        return self.caches.revision_loads.get(
            (source.repo_root or source.root, source.id),
            (revision, tuple(table_hash(table) for table in tables)),
            lambda: self._load_revision(target, tables, revision, None),
        )

    def _load_revision(
        self,
        target: Target,
        tables: list[DocumentTable],
        revision: str,
        files: Sequence[str] | None,
    ) -> LoadResult:
        """リビジョンの文書を、書き出さずに commit の blob から文書の行ごとに集める。"""
        started = time.monotonic()
        source = target.source
        cache = self.caches.revisions
        dates = self.caches.dates.dates(target, revision)
        listed = cache.commit_files(source, revision) if files is None else files
        documents: list[Document] = []
        problems: list[LoadProblem] = []
        counts = LoadCounts()
        for table in tables:
            found, issues, loaded = cache.load_table(source, table, dates, listed, revision)
            documents.extend(found)
            problems.extend(issues)
            counts.add(loaded)
        seconds = time.monotonic() - started
        log_load("revision", source.id, revision, counts, seconds, first=not documents)
        return to_result(source.id, documents, problems, counts)

    def _load_worktree(
        self, target: Target, tables: list[DocumentTable], files: Sequence[str] | None
    ) -> LoadResult:
        """作業ツリーの文書を集める。"""
        # ワークツリーを読む: ワークツリーごとの排他の中で、たどった結果を使い回す
        if target.worktree is not None and files is None:
            return self.caches.worktree_walks.load(
                target.source.id,
                target.base,
                tables,
                functools.partial(self._load_walked, target, tables),
            )
        started = time.monotonic()
        root = target.base
        result = self._load_walked(
            target, tables, list(walk_files(root)) if files is None else files
        )
        place = "folder" if target.worktree is None else "worktree"
        folder = (target.source.id, root)
        first = place == "folder" and folder not in self._seen_folders
        if first:
            self._seen_folders.add(folder)
        seconds = time.monotonic() - started
        log_load(place, target.source.id, str(root), result.counts, seconds, first=first)
        return result

    def _load_walked(
        self,
        target: Target,
        tables: list[DocumentTable],
        files: Sequence[str],
        collected: dict[str, list[str]] | None = None,
    ) -> LoadResult:
        """たどった作業ツリーのファイルから、文書の行の文書を集める。"""
        root = target.base
        source_id = target.source.id
        dates = self.caches.dates.dates(target, None)
        loaded = self.caches.files.load_tables(root, tables, source_id, dates, files, collected)
        # 削除されたファイルのキャッシュを捨てる
        self.caches.files.discard(root, {table.id for table in tables}, loaded.seen)
        return to_result(source_id, loaded.documents, loaded.problems, loaded.counts)
