"""PoC: 保存した正規化済みの文字列で、照合する文書の候補を絞る（最終の判定は今の照合の処理が行う）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.parse_store import LEAF_SEPARATOR, normalize
from project_index.features.search.types import Condition, Group

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.documents.parse_store import ParseStore
    from project_index.features.documents.types import Document

# 絞り込む項目と、照合する列
COLUMNS = {"body": "instr(body, ?)", "*": "instr(body, ?) OR instr(leaves, ?)"}


def _candidates(
    node: Condition | Group,
    ids: Sequence[int],
    store: ParseStore,
    exact: Callable[[Condition, Sequence[int]], set[int]],
) -> set[int] | None:
    """条件に当たりうる文書の番号を返す（絞り込めない条件は `None`）。"""
    if isinstance(node, Group):
        # and: 絞り込める子だけで絞る
        if node.all_of is not None:
            result: set[int] | None = None
            # 本文を照合しない子を先に判定し、本文を照合する文書を減らす
            for child in sorted(node.all_of, key=_reads_body):
                found = _candidates(child, ids if result is None else sorted(result), store, exact)
                if found is not None:
                    result = found if result is None else result & found
            return result
        # or: 全ての子が絞り込める場合だけ絞る
        if node.any_of:
            union: set[int] = set()
            for child in node.any_of:
                found = _candidates(child, ids, store, exact)
                if found is None:
                    return None
                union |= found
            return union
        # not: 絞り込みに使わない
        return None
    column = COLUMNS.get(node.field)
    # 本文を照合しない条件: 今の照合の処理でそのまま判定する
    if column is None:
        return exact(node, ids)
    if node.op not in ("contains", "eq", "prefix", "suffix") or node.case_sensitive:
        return None
    words = [normalize(value) for value in node.values]
    if not words or any(not word or LEAF_SEPARATOR in word for word in words):
        return None
    found_sets = [store.contains(ids, column, word) for word in words]
    return set.intersection(*found_sets) if node.match == "all" else set.union(*found_sets)


def _reads_body(node: Condition | Group) -> bool:
    """本文を照合する条件を含むか。"""
    if isinstance(node, Group):
        children = node.all_of or node.any_of or ([node.not_] if node.not_ is not None else [])
        return any(_reads_body(child) for child in children)
    return node.field in COLUMNS


def narrow(
    node: Condition | Group | None,
    documents: list[Document],
    store: ParseStore,
    match: Callable[[Condition, Document], bool],
) -> list[Document]:
    """保存した文字列で候補を絞った文書を、元の順で返す。"""
    # 本文を照合しない条件だけ: 今の照合の処理のままで速い
    if node is None or not _reads_body(node):
        return documents
    by_id = {document.text_id: document for document in documents if document.text_id}
    ids = list(by_id)

    def exact(condition: Condition, among: Sequence[int]) -> set[int]:
        return {number for number in among if match(condition, by_id[number])}

    found = _candidates(node, ids, store, exact)
    if found is None:
        return documents
    # 保存していない文書（SQLite の表の行など）は残す
    return [d for d in documents if not d.text_id or d.text_id in found]
