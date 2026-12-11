"""`list_changes` の処理。"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

from project_index.features.access.service import resolve_read_targets
from project_index.features.changes.items import ItemContext, change_items, sqlite_filter_notes
from project_index.features.changes.sides import last_read_sides, range_sides
from project_index.features.changes.types import (
    ChangeItem,
    ChangesRequest,
    ChangesResult,
    RangePoint,
)
from project_index.features.search.cursor import decode_cursor, encode_cursor
from project_index.features.search.fields import known_fields
from project_index.features.search.filter_check import check_filter
from project_index.features.search.filters import (
    compile_regex,
)
from project_index.features.search.service import excluded_note
from project_index.features.search.types import (
    LIMIT_MAX,
    MAX_CHARS_LIMIT,
    SearchRequest,
)
from project_index.features.seen.types import SessionKey
from project_index.shared.errors import InvalidArgumentError, LastReadNotFoundError, Violation
from project_index.shared.hashing import value_hash

if TYPE_CHECKING:
    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.sources.registry import SourceRegistry

MULTI_SOURCE_MIN = 2


def _invalid(violations: list[Violation]) -> InvalidArgumentError:
    """引数の違反を `InvalidArgumentError` にする。"""
    return InvalidArgumentError(
        message=f"引数が正しくありません: {len(violations)} 件", violations=violations
    )


def _check_request(request: ChangesRequest) -> None:
    """`from` の無い `to` と、正規表現として読めない `contains.value` を違反にする。"""
    if request.to is not None and request.from_ is None:
        raise _invalid(
            [Violation(path="to", rule="to には from が要ります", fix="from も指定してください")]
        )
    query = request.contains
    if query is None or not query.regex:
        return
    try:
        compile_regex(query.value, case_sensitive=query.case_sensitive)
    except re.error as error:
        raise _invalid(
            [
                Violation(
                    path="contains.value",
                    rule=f"正規表現として読み込めません（{error}）",
                    fix="正規表現として正しい値にしてください",
                )
            ]
        ) from error


def _check_git(targets: list[Target]) -> None:
    """区間を指す呼び出しで、Git の管理外の配信元を違反にする。"""
    for target in targets:
        if not target.source.is_git:
            # disk の配信元は Git のリポジトリの中でも区間を指せない
            reason = (
                "disk の配信元のため区間を指定できません"
                if target.source.storage == "disk"
                else "Git の管理外なので区間を指せません"
            )
            raise _invalid(
                [
                    Violation(
                        path="from",
                        rule=f"{target.source.id} は {reason}",
                        fix="from を省くと、この会話で前回読んだ時点からの変更を返却します",
                    )
                ]
            )


def _bounded(request: ChangesRequest, notes: list[str]) -> tuple[int, int]:
    """`limit`・`max_chars` を上限に丸める（丸めたら注意書きを足す）。"""
    limit = request.limit
    if limit < 1:
        raise _invalid([Violation(path="limit", rule="1 以上にしてください")])
    if limit > LIMIT_MAX:
        limit = LIMIT_MAX
        notes.append(f"limit {request.limit} は上限 {LIMIT_MAX} に丸めました")
    max_chars = request.max_chars
    if max_chars > MAX_CHARS_LIMIT:
        max_chars = MAX_CHARS_LIMIT
        notes.append(f"max_chars {request.max_chars} は上限 {MAX_CHARS_LIMIT} に丸めました")
    return limit, max_chars


def _page(window: list[ChangeItem], max_chars: int) -> tuple[list[ChangeItem], bool]:
    """先頭から `max_chars` に収まる項目を返す（1 件目は収まらなくても返す）。"""
    items: list[ChangeItem] = []
    size = 0
    for item in window:
        item_size = len(item.id) + sum(len(key) for key in item.keys) + len(item.diff or "")
        if items and size + item_size > max_chars:
            return items, True
        items.append(item)
        size += item_size
    return items, False


def list_changes(
    request: ChangesRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    seen: SeenStore,
) -> ChangesResult:
    """`list_changes` の要求を処理して変更の結果を返す。"""
    _check_request(request)
    targets = resolve_read_targets(
        registry=registry,
        source=request.source,
        worktree=request.worktree,
        cwd=request.cwd,
        outside_scope=request.outside_scope,
    )
    if request.from_ is not None:
        _check_git(targets)
    key = SessionKey.of(request.session_id, request.agent_id)
    notes: list[str] = []
    fields = known_fields(
        store.row_schema(target, table.id)
        for target in targets
        for table in target.source.config.documents
        if table.enabled
    )
    violations = check_filter(SearchRequest(filter=request.filter, order_by=[]), fields)
    if violations:
        raise _invalid(violations)
    context = ItemContext(
        request=request,
        store=store,
        multi_source=len(targets) >= MULTI_SOURCE_MIN,
        fields=fields,
    )
    entries: list[tuple[int, ChangeItem]] = []
    points: list[tuple[RangePoint, RangePoint]] = []
    any_last_read = False
    excluded = 0
    for index, target in enumerate(targets):
        sides = (
            range_sides(store, target, request)
            if request.from_ is not None
            else last_read_sides(store, seen, key, target, request)
        )
        any_last_read = any_last_read or sides.read_before
        points.append((sides.from_point, sides.to_point))
        items, excluded_here = change_items(context, target, sides)
        excluded += excluded_here
        entries.extend((index, item) for item, _ in items)
    if request.from_ is None and not any_last_read:
        raise LastReadNotFoundError(
            message="この会話で参照した記録がありません。from を指定してください",
            next_steps=["from に commit やブランチを指定してください"],
        )
    entries.sort(key=lambda entry: (entry[0], entry[1].id))
    if excluded:
        notes.append(excluded_note(excluded))
    notes.extend(sqlite_filter_notes(request, targets))
    result = _result(request, targets, points, [item for _, item in entries], notes)
    return replace(result, excluded_count=excluded or None)


def _result(
    request: ChangesRequest,
    targets: list[Target],
    points: list[tuple[RangePoint, RangePoint]],
    entries: list[ChangeItem],
    notes: list[str],
) -> ChangesResult:
    """並べた項目を続きの位置と `max_chars` で切り出し、変更の結果にする。"""
    limit, max_chars = _bounded(request, notes)
    fingerprint = value_hash(
        request.model_dump(mode="json", exclude={"cursor", "limit", "max_chars"}, by_alias=True)
    )
    start = decode_cursor(request.cursor, fingerprint) if request.cursor else 0
    items, truncated = _page(entries[start : start + limit], max_chars)
    next_position = start + len(items)
    next_cursor = (
        encode_cursor(next_position, fingerprint) if next_position < len(entries) else None
    )
    if truncated:
        notes.append(
            f"max_chars {max_chars} で打ち切りました。cursor を指定すると続きを取得できます"
        )
    # 複数の配信元を比べたときは、配信元ごとの区間を先頭に並べる
    if len(points) >= MULTI_SOURCE_MIN:
        for target, (from_point, to_point) in zip(targets, points, strict=True):
            notes.insert(
                0,
                f"{target.source.id}: {from_point.commit or from_point.input} → "
                f"{to_point.commit or to_point.input}",
            )
    return ChangesResult(
        range_from=points[0][0],
        range_to=points[0][1],
        total_count=len(entries),
        items=items,
        next_cursor=next_cursor,
        truncated=truncated,
        notes=notes,
        outside_scope=any(target.outside_scope for target in targets),
    )
