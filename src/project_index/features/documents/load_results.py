"""集めた文書からの、読み込みの結果の組み立て。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from project_index.features.documents.types import Document, LoadProblem, LoadResult

if TYPE_CHECKING:
    from project_index.features.documents.parsed import LoadCounts

logger = logging.getLogger(__name__)


def to_result(
    source_id: str, documents: list[Document], problems: list[LoadProblem], counts: LoadCounts
) -> LoadResult:
    """集めた文書から ID の重なりを除き、読み込みの結果にする。"""
    duplicates: list[Document] = []
    unique = _unique(documents, problems, duplicates)
    problems.sort(key=lambda problem: problem.path)
    for problem in problems:
        logger.debug("%s: %s: %s", source_id, problem.path, problem.reason)
    return LoadResult(documents=unique, problems=problems, duplicates=duplicates, counts=counts)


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
