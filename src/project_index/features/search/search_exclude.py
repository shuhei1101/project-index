"""配信元の設定の search_exclude の検査と、文書の除外の判定。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError

from project_index.features.search.fields import known_fields
from project_index.features.search.filter_check import check_tree
from project_index.features.search.filters import match_filter, walk_conditions
from project_index.features.search.types import Condition, Group
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.features.sources.types import DocumentTable


# 条件の木の型（`and`・`or`・`not` のどれかを持てば束、それ以外は条件 1 つ）
_GROUP_KEYS = ("and", "or", "not")


# 既定の検索から除く条件に使えない項目（本文・全項目）。`@` で始まる計算項目も使えない
_UNEXCLUDABLE_FIELDS = ("body", "*")


def _parse_tree(value: object) -> Condition | Group:
    """設定の値を条件の木の型として読む（読めなければ `ValidationError` を送る）。"""
    if isinstance(value, dict) and any(key in value for key in _GROUP_KEYS):
        return TypeAdapter(Group).validate_python(value)
    return TypeAdapter(Condition).validate_python(value)


def check_exclusion(
    value: object, path: str, *, fields: Mapping[str, FieldType]
) -> list[Violation]:
    """配信元の設定の `search_exclude` の条件の木の構造・項目・値の違反を返す。"""
    try:
        node = _parse_tree(value)
    except ValidationError as error:
        return [
            Violation(
                path=".".join([path, *(str(part) for part in item["loc"])]),
                rule=item["msg"],
            )
            for item in error.errors()
        ]
    violations = check_tree(node, path, fields)
    for node_path, child in walk_conditions(node, path):
        if isinstance(child, Condition) and (
            child.field in _UNEXCLUDABLE_FIELDS or child.field.startswith("@")
        ):
            violations.append(
                Violation(
                    path=f"{node_path}.field",
                    rule=f"既定の検索から除く条件に使用できない項目です（{child.field}）",
                    fix="共通のキーか種類の項目を指定してください",
                )
            )
    # 計算項目は使える項目の一覧に無いこともあり、知らない項目の違反と重ならないようにする
    return _unique_paths(violations)


def _unique_paths(violations: list[Violation]) -> list[Violation]:
    """同じパスの違反は、後に足した違反（除く条件に使用できない項目）を残す。"""
    latest = {violation.path: violation for violation in violations}
    return [violation for violation in violations if latest[violation.path] is violation]


def exclusion_of(table: DocumentTable) -> Condition | Group | None:
    """文書の行の `search_exclude` を条件の木にする。"""
    if table.search_exclude is None:
        return None
    return _parse_tree(table.search_exclude)


def is_excluded(
    document: Document,
    condition: Condition | Group | None,
    *,
    fields: Mapping[str, FieldType],
    today: date,
) -> bool:
    """文書が除く条件に該当するかを返す。"""
    if condition is None:
        return False
    return match_filter(condition, document, fields=fields, today=today)


def exclusion_flags(
    target: Target,
    documents: Sequence[Document],
    *,
    store: DocumentStore,
    today: date,
    schema_target: Target | None = None,
) -> list[bool]:
    """参照する場所の文書ごとに、文書の行の `search_exclude` に該当するかを並べて返却する。

    `schema_target` を指定すると、使える項目を作る種類のスキーマをその場所から参照する。
    """
    rows = [table for table in target.source.config.documents if table.enabled]
    # 除く条件を持つ行が無い: スキーマを参照せずに、どの文書も該当しない
    if not any(table.search_exclude is not None for table in rows):
        return [False] * len(documents)
    schemas_from = schema_target or target
    fields = known_fields(store.row_schema(schemas_from, table.id) for table in rows)
    conditions: dict[str, Condition | Group | None] = {}
    flags: list[bool] = []
    for document in documents:
        if document.kind not in conditions:
            conditions[document.kind] = exclusion_of(target.source.table(document.kind))
        flags.append(is_excluded(document, conditions[document.kind], fields=fields, today=today))
    return flags
