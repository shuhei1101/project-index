"""`nav` の `auto` の当たる文書の数・`filter` の検証・警告。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic import ValidationError

from project_index.features.access.types import Target
from project_index.features.documents.pages import page_path
from project_index.features.read.types import NavAutoCount
from project_index.features.search.fields import NO_COLUMNS, known_fields, with_metadata_fields
from project_index.features.search.filter_check import check_filter
from project_index.features.search.filters import match_filter
from project_index.features.search.types import Condition, Group, SearchRequest
from project_index.shared.errors import Violation
from project_index.shared.narrowing import as_yaml_list, as_yaml_object

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping, Sequence

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.features.sources.types import ServedSource
    from project_index.shared.json_types import YamlMapping, YamlObject, YamlValue

logger = logging.getLogger(__name__)
# 行の metadata の対応付けを指定しないときの空の対応（行の ID → 共通のキー → 列名）
NO_ROW_COLUMNS: Mapping[str, Mapping[str, str]] = MappingProxyType({})


def _filter_of(spec: YamlMapping) -> Condition | Group | None:
    """`auto.filter` を条件の木にする（読めない条件は `ValidationError`）。"""
    raw = spec.get("filter")
    return None if raw is None else SearchRequest.model_validate({"filter": raw}).filter


def _filter_value(spec: YamlMapping) -> YamlObject | None:
    """`auto.filter` の値を返す（辞書でなければ `None`）。"""
    raw = spec.get("filter")
    return raw if isinstance(raw, dict) else None


def _select(
    documents: Sequence[Document],
    spec: YamlMapping,
    *,
    fields: Mapping[str, FieldType],
    today: date,
    columns: Mapping[str, Mapping[str, str]],
) -> list[Document]:
    """`auto` の `document` と `filter` に当たる文書を、文書のページのパスの昇順で返す。"""
    kind = spec.get("document")
    found = sorted((d for d in documents if kind is None or d.kind == str(kind)), key=page_path)
    try:
        node = _filter_of(spec)
    except ValidationError:
        return []
    if node is None:
        return found
    # 文書の種類（行の ID）の metadata の対応付けで照合する
    return [
        d
        for d in found
        if match_filter(
            node, d, fields=fields, today=today, columns=columns.get(d.kind, NO_COLUMNS)
        )
    ]


def _walk_autos(items: YamlValue, path: str) -> Iterator[tuple[str, YamlObject]]:
    """`items[]` を `group` の入れ子までたどり、`auto` のキーのパスと値を返す。"""
    for index, item in enumerate(as_yaml_list(items)):
        item_path = f"{path}[{index}]"
        if not isinstance(item, dict):
            continue
        if "group" in item:
            yield from _walk_autos(item.get("items"), f"{item_path}.items")
        elif "auto" in item:
            yield f"{item_path}.auto", as_yaml_object(item["auto"])


def _autos(nav: YamlMapping) -> Iterator[tuple[str, str, YamlObject]]:
    """`nav` を上からたどり、`auto` ごとのキーのパス・タブの名前・値を返す。"""
    for index, tab in enumerate(as_yaml_list(nav.get("tabs"))):
        if not isinstance(tab, dict):
            continue
        for path, spec in _walk_autos(tab.get("items"), f"nav.tabs[{index}].items"):
            yield path, str(tab.get("title", "")), spec


def nav_auto_counts(
    nav: YamlMapping,
    documents: Sequence[Document],
    *,
    fields: Mapping[str, FieldType],
    today: date,
    columns: Mapping[str, Mapping[str, str]] = NO_ROW_COLUMNS,
) -> list[NavAutoCount]:
    """`nav` の全ての `auto` について、条件に当たる文書を数える。"""
    return [
        NavAutoCount(
            path=path,
            tab=tab,
            filter=_filter_value(spec),
            count=len(_select(documents, spec, fields=fields, today=today, columns=columns)),
        )
        for path, tab, spec in _autos(nav)
    ]


def check_nav_filters(
    nav: YamlMapping, *, table_ids: Collection[str], fields: Mapping[str, FieldType]
) -> list[Violation]:
    """`nav` の `auto` の `document` と `filter` が使えるかを確かめる。"""
    violations: list[Violation] = []
    for path, _, spec in _autos(nav):
        document = spec.get("document")
        if document is not None and str(document) not in table_ids:
            violations.append(Violation(path=f"{path}.document", rule="存在しない ID"))
        if spec.get("filter") is None:
            continue
        try:
            request = SearchRequest.model_validate({"filter": spec["filter"]})
        except ValidationError as error:
            violations.append(
                Violation(path=f"{path}.filter", rule=f"条件として読み込めません（{error}）")
            )
            continue
        violations.extend(
            Violation(
                path=f"{path}.{violation.path}" if violation.path.startswith("filter") else path,
                rule=violation.rule,
                fix=violation.fix,
            )
            for violation in check_filter(request, fields)
        )
    return violations


def nav_warnings(
    store: DocumentStore, source: ServedSource, *, today: date | None = None
) -> list[Violation]:
    """配信元のクローン本体の文書で、使えない条件とどの文書にも当たらない条件を警告にする。"""
    nav = source.config.nav
    if not nav:
        return []
    today = today or datetime.now(UTC).astimezone().date()
    target = Target(source, source.root, None, None, "read")
    documents = store.load(target).documents
    # 裏の処理のスレッドでは、手順ごとに裏の処理の 1 件にする（要求のスレッドでは何もしない）
    gate = store.gate
    with gate.unit():
        fields, columns = nav_fields(store, target, source)
    table_ids = [row.id for row in source.config.documents if row.enabled]
    with gate.unit():
        filter_warnings = check_nav_filters(nav, table_ids=table_ids, fields=fields)
    with gate.unit():
        counts = nav_auto_counts(nav, documents, fields=fields, today=today, columns=columns)
    return [*filter_warnings, *zero_count_warnings(counts)]


def nav_fields(
    store: DocumentStore, target: Target, source: ServedSource
) -> tuple[dict[str, FieldType], dict[str, dict[str, str]]]:
    """`nav` の条件の使える項目と、行の ID → その行の `metadata` を返す。"""
    rows = [row for row in source.config.documents if row.enabled]
    schemas = {row.id: store.row_schema(target, row.id) for row in rows}
    fields = with_metadata_fields(
        known_fields(schemas.values()),
        # 型は行ごとに、その行のスキーマだけで作った使える項目から引く
        ((row, known_fields([schemas[row.id]])) for row in rows),
    )
    return fields, {row.id: dict(row.metadata) for row in rows}


def zero_count_warnings(counts: Sequence[NavAutoCount]) -> list[Violation]:
    """`count` が 0 の `auto` を警告にする。"""
    return [
        Violation(
            path=f"{count.path}.filter" if count.filter is not None else count.path,
            rule=(
                f"{count.tab}: 条件 {json.dumps(count.filter, ensure_ascii=False)}"
                " に該当する文書がありません"
            ),
        )
        for count in counts
        if not count.count
    ]
