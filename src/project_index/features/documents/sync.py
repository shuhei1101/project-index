"""配信元のメタデータのずれの確認。"""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from project_index.features.access.types import Target
from project_index.features.documents.aliases import collect_aliases
from project_index.features.documents.common_keys import mismatched_common_key_lines
from project_index.features.documents.fields import missing_ref_fields, unresolved_related
from project_index.features.documents.indexable import walk_files
from project_index.features.documents.loader import collect_files, unindexed_files
from project_index.features.documents.sqlite_documents import sqlite_root
from project_index.features.documents.sqlite_rows import inspect_table
from project_index.features.documents.types import SyncReport
from project_index.integrations.git import ignored_paths

if TYPE_CHECKING:
    from collections.abc import Collection

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document, LoadResult
    from project_index.features.sources.types import DocumentTable, ServedSource


def _shared_files(
    source: ServedSource, result: LoadResult, files: list[str]
) -> dict[str, list[str]]:
    """2 つ以上の有効な行が文書にするファイルと、その行の ID（`documents[]` の順）を返す。"""
    rows: dict[str, list[str]] = {}
    for table in (row for row in source.config.documents if row.enabled):
        for path in _row_files(source, table, result, files):
            ids = rows.setdefault(path, [])
            if table.id not in ids:
                ids.append(table.id)
    return {path: ids for path, ids in sorted(rows.items()) if len(ids) > 1}


def _duplicate_ids(result: LoadResult, shared: Collection[str]) -> list[str]:
    """ID が先の文書と重なり除外した文書を、先の文書との組で返す（同じファイルの重なりに数えたものを除く）。"""
    first = {document.id: document for document in result.documents}
    pairs: list[str] = []
    for document in sorted(result.duplicates, key=lambda duplicate: duplicate.path):
        earlier = first[document.id]
        earlier_file = earlier.body_path or earlier.path
        document_file = document.body_path or document.path
        # 別の行が同じファイルを文書にした重なりは duplicate_files が示すため数えない
        if (
            earlier.kind != document.kind
            and earlier_file == document_file
            and document_file in shared
        ):
            continue
        pairs.append(
            f"{document.id}: {earlier.kind}（{earlier_file}）・{document.kind}（{document_file}）"
        )
    return pairs


def _row_files(
    source: ServedSource, table: DocumentTable, result: LoadResult, files: list[str]
) -> set[str]:
    """行が文書にするファイル（`body_file` の無い `records` の行は空）を返す。"""
    # 読めず文書にならないファイルも、その行が文書にするファイルに数える
    if table.records is None:
        return set(collect_files(source.root, table, files=files))
    if table.body_file is None:
        return set()
    # ID が重なり除いた文書の本文のファイルも数える
    return {
        document.body_path
        for document in [*result.documents, *result.duplicates]
        if document.kind == table.id and document.body_path
    }


def _unindexed(
    source: ServedSource,
    table: DocumentTable,
    documents: list[Document],
    files: list[str],
    ignored: Collection[str],
) -> list[str]:
    """`records`・`body_file` の行の索引ごとに、索引に無い本文のファイルを集める。"""
    unindexed: list[str] = []
    # その行でない有効な行の文書になるファイルは、索引に無いファイルに数えない
    others = [other for other in source.config.documents if other.enabled and other.id != table.id]
    # 有効な管理用の YAML の行（この行を含む）に当たる管理用の YAML のフォルダ
    index_dirs = {
        posixpath.dirname(path) or "."
        for row in source.config.documents
        if row.enabled and row.records is not None and row.body_file is not None
        for path in collect_files(source.root, row, files=files)
    }
    for index_path in collect_files(source.root, table, files=files):
        body_paths = {
            document.body_path
            for document in documents
            if document.kind == table.id and document.path == index_path and document.body_path
        }
        unindexed.extend(
            f"{table.id}: {path}"
            for path in unindexed_files(
                source.root,
                index_path,
                body_paths,
                table,
                files=files,
                others=others,
                nested_dirs=_nested_dirs(posixpath.dirname(index_path) or ".", index_dirs),
                ignored=ignored,
            )
        )
    return unindexed


def _nested_dirs(start: str, index_dirs: Collection[str]) -> list[str]:
    """`start` より深いフォルダにある管理用の YAML のフォルダを返す。"""
    # 配信元の直下の管理用の YAML: 直下でない全てのフォルダが深い
    if start == ".":
        return [folder for folder in index_dirs if folder != "."]
    # それ以外: `start` の配下のフォルダだけが深い
    return [folder for folder in index_dirs if folder.startswith(f"{start}/")]


def _sqlite_sync_warnings(store: DocumentStore, source: ServedSource) -> list[str]:
    """SQLite の表の行ごとに表と列を確かめ、違反と警告を `{行の id}: {理由}` の文にする。"""
    warnings: list[str] = []
    for index, table in enumerate(source.config.documents):
        if not table.enabled or table.sqlite is None:
            continue
        # 行 1 つの確かめを裏の処理の 1 件にする
        with store.gate.unit():
            violations, warned = inspect_table(sqlite_root(source), table, index)
        warnings.extend(f"{table.id}: {item.rule}" for item in [*violations, *warned])
    return warnings


def check_sync(store: DocumentStore, source: ServedSource) -> SyncReport:
    """配信元の文書を読み、`metadata` の列の欠け・管理用の YAML のずれ・当たらない関連・同じファイルの重なり・文書の ID の重なり・型に合わない共通のキー・エイリアスのキーの違反を求める。"""
    # 裏の処理のスレッドでは、手順ごと・要素ごとに裏の処理の 1 件にする（全体を 1 つの 1 件で包まない）
    gate = store.gate
    # 配信元のフォルダは 1 回だけたどり、文書の収集と索引に無いファイルの検出で使い回す
    files = list(gate.each(walk_files(source.root)))
    result = store.load(Target(source, source.root, None, None, "read"), files=files)
    missing_refs = [
        f"{document.kind}: {document.id}: {key}（{field}）"
        for document in gate.each(result.documents)
        for key, field in missing_ref_fields(document.data, source.table(document.kind))
    ]
    # Git の配信元だけ、Git が無視するパスを 1 回だけ求めて索引に無いファイルから除く
    with gate.unit():
        ignored = (ignored_paths(source.root) or []) if source.is_git else []
    unindexed = [
        line
        for table in source.config.documents
        if table.enabled and table.records is not None and table.body_file is not None
        for line in gate.each(_unindexed(source, table, result.documents, files, ignored))
    ]
    missing_body_files = [
        f"{problem.path}: {problem.detail}"
        for problem in result.problems
        if problem.reason == "missing_body_file"
    ]
    # 文書の ID の集合は 1 回だけ作り、全ての文書の関連の照合で使い回す
    with gate.unit():
        ids = {document.id for document in result.documents}
    unresolved = [
        f"{document.kind}: {document.id}: {to}"
        for document in gate.each(result.documents)
        for to in unresolved_related(document.metadata, ids)
    ]
    # 2 つ以上の行が文書にするファイルは、同じファイルの重なりと ID の重なりの除外で使い回す
    with gate.unit():
        shared = _shared_files(source, result, files)
    with gate.unit():
        duplicate_ids = _duplicate_ids(result, shared)
    with gate.unit():
        alias_violations = collect_aliases(source, result.documents).violations
    sqlite_warnings = _sqlite_sync_warnings(store, source)
    return SyncReport(
        source_id=source.id,
        missing_refs=missing_refs,
        unindexed_files=unindexed,
        missing_body_files=missing_body_files,
        unresolved_related=unresolved,
        alias_violations=alias_violations,
        duplicate_files=[f"{path}: {'・'.join(ids)}" for path, ids in shared.items()],
        duplicate_ids=duplicate_ids,
        mismatched_common_keys=mismatched_common_key_lines(gate.each(result.documents)),
        sqlite_warnings=sqlite_warnings,
    )
