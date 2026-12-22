"""保存した照合用の文字列での、条件に該当しうる文書の候補の絞り込み。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.types import Document
from project_index.features.search.filters import walk_conditions
from project_index.features.search.types import Condition, Group
from project_index.shared.match_text import LEAF_SEPARATOR, normalize_text

# 本文を参照する項目
_BODY_FIELDS = ("body", "*")
# 該当する文書が、比べる単語を必ず含む演算子
_WORD_OPS = ("contains", "eq", "prefix", "suffix")


def narrow_documents(
    node: Condition | Group | None,
    documents: list[Document],
    store: ParseStore,
    match: Callable[[Condition, Document], bool],
) -> list[Document]:
    """条件に該当しないと確認した文書を除き、残りを元の順で返却する。"""
    # 本文を参照しない条件は、照合そのものが速いため絞り込まない
    if node is None or not _refers_body(node):
        return documents
    found = _Narrowing(documents, store, match).candidates(node, set(range(len(documents))))
    if found is None:
        return documents
    return [documents[index] for index in sorted(found)]


def _refers_body(node: Condition | Group) -> bool:
    """条件の木に、本文を参照する条件があるか。"""
    return any(
        isinstance(item, Condition) and item.field in _BODY_FIELDS
        for _, item in walk_conditions(node, "")
    )


@dataclass(frozen=True, slots=True)
class _Narrowing:
    """1 回の絞り込みで共通の、文書・保存先・条件の照合。"""

    documents: Sequence[Document]
    store: ParseStore
    match: Callable[[Condition, Document], bool]

    def candidates(self, node: Condition | Group, scope: set[int]) -> set[int] | None:
        """`scope` の文書のうち、条件に該当しうる文書の番号を返却する（絞り込めなければ `None`）。"""
        if isinstance(node, Condition):
            # 本文を参照しない条件: 照合の結果がそのまま候補になる
            if node.field not in _BODY_FIELDS:
                return {index for index in scope if self.match(node, self.documents[index])}
            return self._word_candidates(node, scope)
        if node.all_of is not None:
            return self._all_candidates(node.all_of, scope)
        if node.any_of is not None:
            return self._any_candidates(node.any_of, scope)
        # 否定: 含まないと確認した文書が該当するため、絞り込めない
        return None

    def _all_candidates(
        self, children: Sequence[Condition | Group], scope: set[int]
    ) -> set[int] | None:
        """絞り込める子の共通部分を返却する。"""
        found: set[int] | None = None
        # 本文を参照しない子を先に判定し、残った文書のみを保存先で照合する
        for child in sorted(children, key=_refers_body):
            narrowed = self.candidates(child, scope if found is None else found)
            if narrowed is not None:
                found = narrowed
        return found

    def _any_candidates(
        self, children: Sequence[Condition | Group], scope: set[int]
    ) -> set[int] | None:
        """全ての子の和集合を返却する（1 つでも絞り込めない子があれば `None`）。"""
        found: set[int] = set()
        for child in children:
            narrowed = self.candidates(child, scope)
            if narrowed is None:
                return None
            found |= narrowed
        return found

    def _word_candidates(self, condition: Condition, scope: set[int]) -> set[int] | None:
        """単語を含まないと確認した文書を除いた文書の番号を返却する。"""
        words = [normalize_text(value) for value in condition.values]
        # 大文字小文字を区別する条件と、ほかの演算子は、正規化した文字列で確認できない
        if condition.op not in _WORD_OPS or condition.case_sensitive:
            return None
        if not words or not all(map(_is_searchable, words)):
            return None
        matched = [scope - self._unmatched(condition.field, word, scope) for word in words]
        found = matched[0]
        for other in matched[1:]:
            found = found & other if condition.match == "all" else found | other
        return found

    def _unmatched(self, field: str, word: str, scope: set[int]) -> set[int]:
        """本文と、`*` なら文書の値の両方に、単語を含まないと確認した文書の番号を返却する。"""
        # 保存した行が無い文書は確認できないため、候補に残す
        body_rows = {
            index: origin.body.row
            for index in sorted(scope)
            if (origin := self.documents[index].origin) is not None and origin.body.row is not None
        }
        unmatched = self.store.unmatched_bodies(list(dict.fromkeys(body_rows.values())), word)
        found = {index for index, row in body_rows.items() if row in unmatched}
        if field == "body":
            return found
        document_rows = {
            index: origin.document.row
            for index in sorted(found)
            if (origin := self.documents[index].origin) is not None
            and origin.document.row is not None
        }
        unmatched = self.store.unmatched_documents(
            list(dict.fromkeys(document_rows.values())), word
        )
        return {index for index, row in document_rows.items() if row in unmatched}


def _is_searchable(word: str) -> bool:
    """保存した文字列で照合できる単語か（空・値の区切りを含む・UTF-8 にできない単語は照合できない）。"""
    if not word or LEAF_SEPARATOR in word:
        return False
    return not any("\ud800" <= char <= "\udfff" for char in word)
