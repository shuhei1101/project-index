"""変更の一覧の要素の組み立て。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Literal

from project_index.features.changes.compare import changed_keys, diff_lines
from project_index.features.changes.types import (
    ChangeItem,
    ChangesRequest,
)
from project_index.features.documents.store import DocumentStore
from project_index.features.search.fields import FieldType
from project_index.features.search.filters import (
    match_filter,
)
from project_index.features.search.search_exclude import (
    exclusion_of,
    is_excluded,
)
from project_index.features.search.types import (
    Condition,
)

if TYPE_CHECKING:
    from project_index.features.access.types import Target
    from project_index.features.changes.sides import Sides
    from project_index.features.documents.types import Document
    from project_index.shared.json_types import YamlObject


ChangeKind = Literal["added", "modified", "deleted", "unchanged"]

BODY = "body"


def _content(document: Document) -> YamlObject:
    """比べる内容（`body_path` のある文書は `body` も 1 つのキーにする）。"""
    if document.body_path is None:
        return dict(document.data)
    return {**document.data, BODY: document.body}


def _change_kind(
    old: Document | None, new: Document | None, changed: bool, *, contains: bool
) -> ChangeKind | None:
    """前後の文書の有無と変わったキーから変更の種類を決める（変更が無ければ `None`）。"""
    if old is None and new is None:
        # 区間の中で語が入って消え、両端に文書が無い
        return "unchanged"
    if old is None:
        return "added"
    if new is None:
        return "deleted"
    if changed:
        return "modified"
    # 語の増減で残した文書は、内容が変わらなくても返す
    return "unchanged" if contains else None


@dataclass(frozen=True)
class ItemContext:
    """変更の項目を作るときに共通の要求・部品・配信元の数・使える項目。"""

    request: ChangesRequest
    store: DocumentStore
    multi_source: bool
    fields: dict[str, FieldType]


def _excluded_pair(
    context: ItemContext, target: Target, documents: list[Document], today: date
) -> bool:
    """存在する区間の端の文書の全てが、行の `search_exclude` に該当するか。"""
    conditions = [exclusion_of(target.source.table(document.kind)) for document in documents]
    return all(
        is_excluded(document, condition, fields=context.fields, today=today)
        for document, condition in zip(documents, conditions, strict=True)
    ) and any(condition is not None for condition in conditions)


def _change_entry(
    context: ItemContext, target: Target, sides: Sides, doc_id: str, today: date
) -> tuple[ChangeItem, Document, bool] | None:
    """文書 1 つの変更の項目・条件の照合に使った文書・除く条件に該当するかを返す（返さない文書は `None`）。"""
    request = context.request
    query = request.contains
    # 語の増減を持たない文書は残さない
    if query is not None and doc_id not in sides.word_changes:
        return None
    old, new = sides.before.get(doc_id), sides.after.get(doc_id)
    values = changed_keys(
        _content(old) if old else {},
        _content(new) if new else {},
        ignore=target.source.config.diff_ignore_keys,
    )
    change = _change_kind(old, new, bool(values), contains=query is not None)
    if change is None:
        return None
    judged = new or old or sides.word_documents[doc_id]
    if not match_filter(request.filter, judged, fields=context.fields, today=today):
        return None
    present = [document for document in (old, new) if document is not None] or [judged]
    excluded = _excluded_pair(context, target, present, today)
    item = _change_item(context, target, sides, doc_id, change, values, (old, new))
    return item, judged, excluded


def _sqlite_kinds(targets: list[Target]) -> set[str]:
    """読む場所の配信元の、SQLite の表を指す行の種類を返す。"""
    return {
        table.id
        for target in targets
        for table in target.source.config.documents
        if table.sqlite is not None
    }


def sqlite_filter_notes(request: ChangesRequest, targets: list[Target]) -> list[str]:
    """`filter` が `kind` で SQLite の表の行の種類だけを指すとき、対象外である旨の知らせを返す。"""
    condition = request.filter
    sqlite_kinds = _sqlite_kinds(targets)
    # kind の eq の 1 つの条件で、指す種類が全て SQLite の表の行の種類
    if (
        isinstance(condition, Condition)
        and condition.field == "kind"
        and condition.op == "eq"
        and condition.values
        and set(condition.values) <= sqlite_kinds
    ):
        kinds = "・".join(condition.values)
        return [f"SQLite の表の行の種類（{kinds}）は履歴を持たないので list_changes の対象外です"]
    return []


def change_items(
    context: ItemContext, target: Target, sides: Sides
) -> tuple[list[tuple[ChangeItem, Document]], int]:
    """配信元 1 つの前と後の文書を突き合わせ、変更の項目と条件の照合に使った文書・除いた件数を返す。"""
    today = datetime.now(UTC).astimezone().date()
    items: list[tuple[ChangeItem, Document]] = []
    excluded_count = 0
    sqlite_kinds = _sqlite_kinds([target])
    for doc_id in sorted({*sides.before, *sides.after, *sides.word_changes}):
        # SQLite の表の行の文書: 履歴を持たないので比べない
        pair = (sides.before.get(doc_id), sides.after.get(doc_id))
        if any(document is not None and document.kind in sqlite_kinds for document in pair):
            continue
        entry = _change_entry(context, target, sides, doc_id, today)
        if entry is None:
            continue
        item, judged, excluded = entry
        if excluded and not context.request.include_excluded:
            excluded_count += 1
            continue
        items.append((replace(item, excluded=True) if excluded else item, judged))
    return items, excluded_count


def _change_item(
    context: ItemContext,
    target: Target,
    sides: Sides,
    doc_id: str,
    change: ChangeKind,
    values: dict[str, tuple[object, object]],
    pair: tuple[Document | None, Document | None],
) -> ChangeItem:
    """変更の項目 1 件を作る（`to` が無ければ後の文書の場所を添える）。"""
    request = context.request
    old, new = pair
    diff = (
        diff_lines(old.body if old else "", new.body if new else "")
        if request.view == "full"
        else None
    )
    location = (
        context.store.location(target, new) if request.to is None and new is not None else None
    )
    return ChangeItem(
        id=doc_id,
        source=target.source.id if context.multi_source else None,
        change=change,
        keys=list(values),
        values=values,
        diff=diff,
        path=location,
        scope=(("section" if request.view == "full" else "summary") if location else None),
        contains_changes=sides.word_changes.get(doc_id) if request.contains is not None else None,
    )
