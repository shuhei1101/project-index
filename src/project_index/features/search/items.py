"""検索の結果の要素の組み立てと、文字数の上限に合わせたページの切り出し。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, assert_never

from project_index.features.documents.fields import METADATA_FIELD_TYPES, is_markdown_body
from project_index.features.documents.store import DocumentStore
from project_index.features.search.body_parts import join_ranges, select_ranges
from project_index.features.search.fields import field_values
from project_index.features.search.hits import (
    Hit,
)
from project_index.features.search.snippets import find_snippets, split_lines
from project_index.features.search.types import (
    RELATED_FIELD,
    SUMMARY_FIELDS,
    BodyRange,
    Condition,
    SearchItem,
    SearchRequest,
    Snippet,
)
from project_index.features.seen.types import SEEN_MARK
from project_index.shared.narrowing import is_dict

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.documents.types import Document


BODY = "body"
MATCHES = "@matches"
RELATED_SHRUNK_NOTE = (
    "related は参照先の ID と件数のみを返却しました。"
    'type・when・item は fields: ["related"] か trace_related で取得できます'
)

ARRAY_FIELDS = (
    *(key for key, kind in METADATA_FIELD_TYPES.items() if kind == "array"),
    "@sections",
)


def _cut(value: object, limit: int) -> object:
    """長い文字列を末尾で切り、残りの文字数を添える。"""
    if isinstance(value, str) and len(value) > limit:
        return f"{value[:limit]}…（残り {len(value) - limit} 文字）"
    return value


def _field_value(document: Document, field: str) -> object:
    """項目の値を返す（配列の項目と複数の値は配列、無ければ `None`）。"""
    values = field_values(document, field)
    if not values:
        return None
    return values if len(values) > 1 or field in ARRAY_FIELDS else values[0]


def _related_ids(values: list[object]) -> list[str]:
    """関連の要素のうち文字列の `to` を持つ要素の `to` を、出現順に重複を除いて並べる。"""
    ids: list[str] = []
    for value in values:
        to = value.get("to") if is_dict(value) else None
        if isinstance(to, str) and to not in ids:
            ids.append(to)
    return ids


def _field_names(request: SearchRequest, document: Document) -> list[str]:
    """文書ごとに返す項目の名前を決める。"""
    match request.view:
        case "ids":
            names: list[str] = []
        case "summary":
            names = [*SUMMARY_FIELDS, RELATED_FIELD]
        case "full" | "count":
            names = [
                *SUMMARY_FIELDS,
                BODY,
                *(key for key in document.metadata if key not in SUMMARY_FIELDS),
            ]
        case _:
            assert_never(request.view)
    names.extend(name for name in request.fields if name not in names)
    return [name for name in names if name not in request.exclude_fields and name != "id"]


def _scope(
    document: Document,
    values: Mapping[str, object],
    snippets: list[Snippet],
    field_chars: int,
    *,
    ranged: bool,
    whole_row: bool = False,
) -> Literal["full", "section", "summary"]:
    """返した範囲を決める（本文を切らずに返したら `full`。SQLite の表の行は 1 行が文書の全体）。"""
    if snippets or ranged:
        return "section"
    if not isinstance(values.get(BODY), str):
        return "summary"
    cut = len(document.body) > field_chars
    # records の要素（ファイルの一部）: 本文を切らなくても section
    part = document.record_index is not None and document.body_path is None and not whole_row
    if cut or part:
        return "section"
    return "full"


def _item_size(item: SearchItem) -> int:
    """結果の文字数に数える項目の長さ。"""
    return (
        len(item.id)
        + sum(len(str(value)) for value in item.values.values())
        + sum(
            len(f"{line.line}:{line.text}") for snippet in item.snippets for line in snippet.lines
        )
    )


def _cut_body(
    document: Document, request: SearchRequest, notes: list[str]
) -> tuple[str, list[BodyRange], int]:
    """sections・lines で本文を切り出し、本文・範囲・本文の全体の行数を返す。"""
    lines = split_lines(document.body)
    # Markdown の本文でない文書には sections を渡さず、空の範囲にする
    plain_document = not is_markdown_body(document)
    ranges = select_ranges(
        lines,
        sections=None if plain_document else request.sections,
        line_range=request.lines,
    )
    if request.sections is not None and not ranges:
        if plain_document:
            notes.append(
                f"{document.id}: YAML の文書は sections で切り出せません。lines を使用してください"
            )
        else:
            notes.append(
                f"{document.id}: sections に該当する見出しがありません"
                f"（{', '.join(request.sections)}）"
            )
    return join_ranges(lines, ranges), ranges, len(lines)


@dataclass(frozen=True)
class ItemBuild:
    """結果の項目を作るときに共通の要求と、本文の返し方。"""

    request: SearchRequest
    store: DocumentStore
    multi: bool
    field_chars: int
    cuts_body: bool
    body_conditions: list[Condition]
    seen_ids: dict[str, set[str]]


@dataclass
class _Item:
    """文書 1 件の、返す値・抜粋・切り出した範囲・注意書き。"""

    values: dict[str, object] = field(default_factory=dict[str, object])
    snippets: list[Snippet] = field(default_factory=list[Snippet])
    ranges: list[BodyRange] | None = None
    total_lines: int | None = None
    related_count: int | None = None
    notes: list[str] = field(default_factory=list[str])


def _put_body(build: ItemBuild, hit: Hit, item: _Item) -> None:
    """本文を返す（切り出し・抜粋・返却済みの印・文字数の切り詰め）。"""
    request = build.request
    document = hit.document
    body = document.body
    if build.cuts_body:
        body, item.ranges, item.total_lines = _cut_body(document, request, item.notes)
    if request.snippets is not None:
        context = request.snippets.context_lines
        before, after = request.snippets.before, request.snippets.after
        item.snippets = find_snippets(
            document.body,
            build.body_conditions,
            # 省いた前後の行数は context_lines にする
            before=context if before is None else before,
            after=context if after is None else after,
            max_count=request.snippets.max_per_doc,
            ranges=item.ranges,
        )
        return
    if document.id in build.seen_ids.get(hit.target.source.id, set()):
        item.values[BODY] = SEEN_MARK
        return
    # 切り出した本文は、切り出した後に文字数で切る
    item.values[BODY] = _cut(body, build.field_chars)


def _put_related(document: Document, item: _Item) -> None:
    """関連を参照先の ID の配列と要素の数に縮める（要素が無ければ配置しない）。"""
    values = field_values(document, RELATED_FIELD)
    if not values:
        return
    item.values[RELATED_FIELD] = _related_ids(values)
    item.related_count = len(values)


def _search_item(build: ItemBuild, hit: Hit) -> tuple[SearchItem, list[str]]:
    """当たった文書 1 件を、結果の項目と注意書きにする。"""
    request = build.request
    document = hit.document
    item = _Item()
    for name in _field_names(request, document):
        if name == MATCHES:
            item.values[name] = hit.matches
        elif name == BODY:
            _put_body(build, hit, item)
        elif name == RELATED_FIELD and RELATED_FIELD not in request.fields:
            _put_related(document, item)
        else:
            item.values[name] = _cut(_field_value(document, name), build.field_chars)
    located = (
        request.view in ("summary", "full")
        and request.ref is None
        and item.values.get(BODY) != SEEN_MARK
    )
    scope = (
        _scope(
            document,
            item.values,
            item.snippets,
            build.field_chars,
            ranged=item.ranges is not None,
            whole_row=hit.target.source.table(document.kind).sqlite is not None,
        )
        if located
        else None
    )
    return (
        SearchItem(
            id=document.id,
            source=hit.target.source.id if build.multi else None,
            values=item.values,
            snippets=item.snippets,
            path=build.store.location(hit.target, document) if located else None,
            scope=scope,
            ranges=item.ranges,
            total_lines=item.total_lines,
            excluded=True if hit.excluded else None,
            related_count=item.related_count,
        ),
        item.notes,
    )


@dataclass
class ItemPage:
    """`max_chars` に収めた項目と、返した文書・本文を返した文書。"""

    items: list[SearchItem] = field(default_factory=list[SearchItem])
    used: list[Hit] = field(default_factory=list[Hit])
    returned_bodies: list[Hit] = field(default_factory=list[Hit])
    truncated: bool = False


def fit_page(build: ItemBuild, window: list[Hit], max_chars: int, notes: list[str]) -> ItemPage:
    """先頭から `max_chars` に収まる項目を作る（1 件目は収まらなくても返す）。"""
    page = ItemPage()
    size = 0
    for hit in window:
        item, item_notes = _search_item(build, hit)
        item_size = _item_size(item)
        if page.items and size + item_size > max_chars:
            page.truncated = True
            break
        page.items.append(item)
        notes.extend(item_notes)
        page.used.append(hit)
        size += item_size
        if BODY in item.values and item.values[BODY] != SEEN_MARK:
            page.returned_bodies.append(hit)
    if any(item.related_count is not None for item in page.items):
        notes.append(RELATED_SHRUNK_NOTE)
    return page
