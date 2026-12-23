"""書き換えた文書をまとめての入力の検査にかける処理と、検査に指定する改名前の ID の決定。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.shared.errors import ValidationFailedError, Violation

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from project_index.features.documents.types import Document
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession
    from project_index.features.write.types import WriteResultItem


def renamed_ids(
    results: Sequence[WriteResultItem], before: Collection[str], after: Collection[str]
) -> list[str]:
    """適用に成功した改名のうち、文書が無くなった改名前の ID を求める。"""
    names = dict.fromkeys(
        item.renamed_from
        for item in results
        if item.status == "renamed" and item.renamed_from is not None
    )
    # 続けての改名の途中の ID と、改名の後に作り直した ID は除く
    return [name for name in names if name in before and name not in after]


def batch_failures(
    session: WriteSession,
    checker: DocumentChecker,
    written: Mapping[str, tuple[int, Document]],
    renamed: Sequence[str],
) -> dict[int, ValidationFailedError]:
    """書き換えた文書をまとめての入力の検査にかけ、違反のあった操作の添字ごとに例外をまとめる。"""
    # 書き換えた後に改名した文書の、改名前の要素を除く
    entries = [entry for doc_id, entry in written.items() if doc_id in session.docs]
    if not entries:
        return {}
    results = checker.check_batch(
        session.target,
        [document for _, document in entries],
        on="write",
        renamed_ids=renamed,
        deadline=session.deadline,
    )
    grouped: dict[int, list[Violation]] = {}
    for (index, _), violations in zip(entries, results, strict=True):
        if violations:
            grouped.setdefault(index, []).extend(violations)
    return {
        index: ValidationFailedError(
            message=f"検査に通らない操作があります: {len(violations)} 件", violations=violations
        )
        for index, violations in grouped.items()
    }
