"""文書のページのパスと、ページの文書の特定と、無い ID の例外。"""

from __future__ import annotations

import difflib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.shared.errors import DocumentNotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.documents.types import Document

CANDIDATE_COUNT = 5
CANDIDATE_CUTOFF = 0.6


def page_path(document: Document) -> str:
    """文書を URL のパスにする。"""
    path = PurePosixPath(document.path).with_suffix("").as_posix()
    if document.record_index is not None:
        return f"{path}/{document.id}"
    return path


def find_page(
    documents: Sequence[Document], page: str, *, doc_id: str | None = None
) -> Document | None:
    """文書のページのパスに当たる文書を探す。

    無ければ、文書のファイルか本文のファイルのパスが `page` と同じ最初の文書を返す
    （呼び出し側が本文の相対リンクを本文のファイルのパスで解決して渡すため）。
    `doc_id` を指したときは、文書のファイルか本文のファイルのパスが `page` と同じ文書から ID で選ぶ。
    """
    if doc_id is not None:
        return next(
            (
                document
                for document in documents
                if page in (document.path, document.body_path) and document.id == doc_id
            ),
            None,
        )
    found = next((document for document in documents if page_path(document) == page), None)
    if found is not None:
        return found
    return next(
        (document for document in documents if page in (document.path, document.body_path)),
        None,
    )


def not_found_error(source_id: str, missing: list[str], known: list[str]) -> DocumentNotFoundError:
    """無い ID ごとに近い ID を添えた `DocumentNotFoundError` を作る。"""
    return DocumentNotFoundError(
        message=f"{source_id}: 文書 {', '.join(missing)} はありません",
        missing=missing,
        candidates={
            document_id: difflib.get_close_matches(
                document_id, known, n=CANDIDATE_COUNT, cutoff=CANDIDATE_CUTOFF
            )
            for document_id in missing
        },
        next_steps=["search_docs で ID を探してください"],
    )
