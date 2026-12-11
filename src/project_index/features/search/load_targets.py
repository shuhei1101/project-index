"""検索する配信元の文書の読み込み。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.aliases import collect_aliases, term_ids
from project_index.features.search.excluded_kinds import excluded_kind_notes

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document, LoadProblem
    from project_index.features.search.hits import (
        Hit,
    )
    from project_index.features.search.types import (
        SearchRequest,
    )
    from project_index.shared.json_types import YamlObject


def _problem_notes(problems: Sequence[LoadProblem]) -> list[str]:
    """読み込めなかった文書の知らせを、ファイルと理由の組ごとに 1 行にまとめる。"""
    groups: dict[tuple[str, str], list[LoadProblem]] = {}
    for problem in problems:
        groups.setdefault((problem.path, problem.reason), []).append(problem)
    return [
        # 1 件だけなら、その詳細をそのまま出す
        f"{path} を読み込めないので除きました（{items[0].detail}）"
        if len(items) == 1
        # 2 件以上なら、件数と先頭の詳細を出す
        else f"{path} の {len(items)} 件を読み込めないので除きました（先頭: {items[0].detail}）"
        for (path, _reason), items in groups.items()
    ]


def _sqlite_ref_notes(target: Target, documents: Sequence[Document]) -> list[str]:
    """`ref` を指した読み込みの、SQLite の表の行の種類ごとに今の内容を返した旨の知らせを作る。"""
    kinds = dict.fromkeys(
        document.kind
        for document in documents
        if target.source.table(document.kind).sqlite is not None
    )
    return [f"SQLite の表の行（{kind}）は ref によらず今の内容を返しています" for kind in kinds]


def load_targets(
    request: SearchRequest, store: DocumentStore, targets: list[Target], notes: list[str]
) -> tuple[list[tuple[int, Target, list[Document]]], list[YamlObject]]:
    """読む場所ごとに文書を読み（`term` があれば語の指す文書に絞る）、使える項目のスキーマを集める。"""
    loaded: list[tuple[int, Target, list[Document]]] = []
    schemas: list[YamlObject] = []
    for index, target in enumerate(targets):
        result = store.load(target)
        notes.extend(excluded_kind_notes(target.source, request.filter))
        notes.extend(_problem_notes(result.problems))
        documents = result.documents
        # リビジョンを指した: SQLite の表の行は今の行を返した旨を種類ごとに添える
        if target.ref is not None:
            notes.extend(_sqlite_ref_notes(target, documents))
        if request.term is not None:
            collection = collect_aliases(target.source, documents)
            if not collection.has_alias_rows:
                notes.append(
                    f"{target.source.id}: alias_type を持つ documents の行が無いので"
                    " term に該当する文書はありません"
                )
            ids = term_ids(collection.entries, request.term)
            documents = [document for document in documents if document.id in ids]
        loaded.append((index, target, documents))
        schemas.extend(
            store.row_schema(target, table.id)
            for table in target.source.config.documents
            if table.enabled
        )
    return loaded, schemas


def per_source_counts(targets: list[Target], hits: list[Hit]) -> dict[str, int]:
    """配信元ごとの当たった件数（0 件の配信元は除く）。"""
    counts = {target.source.id: 0 for target in targets}
    for hit in hits:
        counts[hit.target.source.id] += 1
    return {name: count for name, count in counts.items() if count}
