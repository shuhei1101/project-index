"""SQLite の表を指す行の文書の取得と、ファイルの行の結果へのつなぎ。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.types import LoadProblem, LoadResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.documents.sqlite_rows import SqliteRowCache
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import DocumentTable, ServedSource


def sqlite_root(source: ServedSource) -> Path:
    """SQLite のファイルを解く配信元のフォルダ（Git の配信元はクローン本体の同じ場所）を返却する。"""
    # ワークツリーから作り直した配信元: クローン本体の同じ場所にする
    if (
        source.main_root is not None
        and source.repo_root is not None
        and source.root.is_relative_to(source.repo_root)
    ):
        return source.main_root / source.root.relative_to(source.repo_root)
    return source.root


def sqlite_row_documents(
    cache: SqliteRowCache, source: ServedSource, tables: Sequence[DocumentTable]
) -> tuple[list[Document], list[LoadProblem]]:
    """SQLite の表を指す行の文書と、開けない理由などの読めなかったファイルを返却する。"""
    root = sqlite_root(source)
    documents: list[Document] = []
    problems: list[LoadProblem] = []
    for table in tables:
        rows = cache.rows(root, source.id, table)
        documents.extend(rows.documents)
        problems.extend(_sqlite_problems(table, rows.warnings))
    return documents, problems


def with_sqlite_rows(
    cache: SqliteRowCache,
    source: ServedSource,
    result: LoadResult,
    tables: Sequence[DocumentTable],
) -> LoadResult:
    """ファイルの行の結果に、SQLite の表の行の文書をつないだ結果を返却する。"""
    rows, problems = sqlite_row_documents(cache, source, tables)
    known = {document.id for document in result.documents}
    documents = list(result.documents)
    duplicates = list(result.duplicates)
    # ファイルの文書と ID が重なる行: 先のファイルの文書を残す
    for document in rows:
        if document.id in known:
            duplicates.append(document)
            continue
        known.add(document.id)
        documents.append(document)
    merged = sorted([*result.problems, *problems], key=lambda problem: problem.path)
    return LoadResult(
        documents=documents, problems=merged, duplicates=duplicates, counts=result.counts
    )


def _sqlite_problems(table: DocumentTable, warnings: Sequence[str]) -> list[LoadProblem]:
    """SQLite の行の警告を、`sqlite.file` を指す `unreadable` の読めなかったファイルにする。"""
    file = "" if table.sqlite is None else table.sqlite.file
    return [
        LoadProblem(path=file, reason="unreadable", detail=f"{table.id}: {warning}")
        for warning in warnings
    ]
