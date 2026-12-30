"""`ref` を持つ読む場所で、commit を書き出さず全文書も読み込まずに文書のページの文書を引き当てる。"""

import posixpath
import time
from typing import TYPE_CHECKING

from project_index.features.documents.pages import find_page
from project_index.features.documents.parse_reader import log_load
from project_index.features.documents.parsed import LoadCounts

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.revision_cache import RevisionCache
    from project_index.features.documents.types import Document
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable, ServedSource


def find_revision_page(
    cache: RevisionCache,
    source: ServedSource,
    commit: str,
    tables: Sequence[DocumentTable],
    dates_of: Callable[[Sequence[str]], dict[str, FileDates]],
    page: str,
    *,
    doc_id: str | None = None,
) -> Document | None:
    """候補のファイルのみを blob から読み込んで、文書のページの文書を返却する（無ければ `None`）。"""
    started = time.monotonic()
    files = cache.commit_files(source, commit)
    # 行によらない候補（文書のファイル・文書のページのパス）と、本文のファイルを持つ行の候補を文字列の比較で選ぶ
    page_files = [path for path in files if _is_page_path(path, page)]
    body_tables = [table for table in tables if table.body_file is not None]
    # 本文のファイルを持つ行の上のフォルダのファイルのうち、本文に page のファイル名を含むファイルのみ
    # （含まないファイルは page を本文に持たない。本文はパスで絞った後に読む）
    index_files = [
        path
        for path in files
        if _is_ancestor_file(path, page)
        and any(table.matches(path) for table in body_tables)
        and posixpath.basename(page) in (cache.file_text(source, commit, path) or "")
    ]
    # 候補のファイルのみの日時を求める（全履歴のファイルの日時を計算しない）
    dates = dates_of(sorted({*page_files, *index_files}))
    documents: list[Document] = []
    counts = LoadCounts()
    # 行の順に、候補のファイルのみを blob から読み込む（commit 全体の収集の結果は使わず保持もしない）
    for table in tables:
        candidates = page_files if table.body_file is None else [*page_files, *index_files]
        found, _, loaded = cache.load_table(source, table, dates, candidates, commit, partial=True)
        documents.extend(found)
        counts.add(loaded)
    log_load("revision", source.id, commit, counts, time.monotonic() - started, first=False)
    # 候補のファイルのみを読み込むため、全文書の読み込みが ID の重複で除外する文書も返却する場合がある
    return find_page(documents, page, doc_id=doc_id)


def _is_page_path(path: str, page: str) -> bool:
    """文書のファイルのパスか、拡張子を落としたパスが文書のページのパス（records は `{path}/{id}`）に該当するか。"""
    # 文書のファイルのパスそのもの
    if path == page:
        return True
    stem = posixpath.splitext(path)[0]
    # 1 ファイル 1 文書の文書のページのパスと、records の文書の文書のページのパスのフォルダ
    return stem in (page, posixpath.dirname(page))


def _is_ancestor_file(path: str, page: str) -> bool:
    """ファイルのフォルダが page の上のフォルダ（配信元の直下を含む）か。"""
    folder = posixpath.dirname(path)
    return folder == "" or page.startswith(f"{folder}/")
