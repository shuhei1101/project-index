"""`ref` を持つ読む場所で、commit を書き出さず全文書も読み込まずに文書のページの文書を引き当てる。"""

from __future__ import annotations

import functools
import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.documents.pages import find_page

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.revision_cache import RevisionCache
    from project_index.features.documents.types import Document
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable, ServedSource


def is_page_file(path: str, page: str, table: DocumentTable) -> bool:
    """ファイルが、文書のページのパスに該当する文書を持ちうるかを返却する。"""
    # 文書のファイルのパスそのもの
    if path == page:
        return True
    stem = PurePosixPath(path).with_suffix("").as_posix()
    # 1 ファイル 1 文書の文書のページのパス（拡張子を落としたパス）
    if stem == page:
        return True
    # records の文書の文書のページのパス（`{拡張子を落とした path}/{id}`）
    if stem == posixpath.dirname(page):
        return True
    # 本文のファイルを持つ行: page の上のフォルダにある管理用の YAML は、page を本文に持つ行を持ちうる
    if table.body_file is not None:
        folder = posixpath.dirname(path)
        return folder == "" or page.startswith(f"{folder}/")
    return False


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
    # commit のファイルの一覧（書き出さない）
    files = cache.commit_files(source, commit)
    # いずれかの行で候補になるファイルのみの日時を求める（全履歴のファイルの日時を計算しない）
    candidates = [path for path in files if any(is_page_file(path, page, t) for t in tables)]
    dates = dates_of(candidates)
    reader = cache.blob_reader(source.repo_root or source.root)
    documents: list[Document] = []
    # 行の順に、候補のファイルのみを blob から読み込む
    for table in tables:
        found, _ = cache.load_table(
            source,
            source.root,
            table,
            dates,
            files,
            commit,
            reader,
            only=functools.partial(_is_candidate, page=page, table=table),
        )
        documents.extend(found)
    return find_page(documents, page, doc_id=doc_id)


def _is_candidate(path: str, *, page: str, table: DocumentTable) -> bool:
    """`load_table` の `only` に指定する、行を固定した候補のファイルの判定。"""
    return is_page_file(path, page, table)
