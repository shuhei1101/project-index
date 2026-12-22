"""`search_docs` の処理。"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from project_index.features.access.service import resolve_read_targets
from project_index.features.search.cursor import cursor_extras, decode_cursor, encode_cursor
from project_index.features.search.fields import known_fields
from project_index.features.search.filter_check import (
    check_filter,
)
from project_index.features.search.narrow import narrow
from project_index.features.search.filters import (
    match_filter,
)
from project_index.features.search.hits import (
    Hit,
    SeenExclusion,
    exclude_seen,
    seen_excluded_note,
)
from project_index.features.search.items import BODY, MATCHES, ItemBuild, fit_page
from project_index.features.search.load_targets import load_targets, per_source_counts
from project_index.features.search.ordering import group_counts, ordered_hits, random_seed
from project_index.features.search.search_exclude import (
    exclusion_of,
    is_excluded,
)
from project_index.features.search.snippets import count_matches
from project_index.features.search.types import (
    FIELD_CHARS_DEFAULT,
    FIELD_CHARS_FULL,
    LIMIT_MAX,
    MAX_CHARS_LIMIT,
    Condition,
    Group,
    SearchRequest,
    SearchResult,
)
from project_index.features.seen.types import SessionKey
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.hashing import value_hash

if TYPE_CHECKING:
    from project_index.features.documents.parse_store import ParseStore
    from collections.abc import Callable

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.features.seen.store import SeenStore
    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.validation.service import DocumentChecker, ScriptStamps

MULTI_SOURCE_MIN = 2
FINGERPRINT_EXCLUDED = {"cursor", "limit", "max_chars"}


def _invalid(violations: list[Violation]) -> InvalidArgumentError:
    """引数の違反を `InvalidArgumentError` にする。"""
    return InvalidArgumentError(
        message=f"引数が正しくありません: {len(violations)} 件",
        violations=violations,
        next_steps=["describe(source, kind) でスキーマを確認してください"],
    )


def _body_conditions(node: Condition | Group | None) -> list[Condition]:
    """条件の木から、本文を探す条件（`body`・`*` の条件）を集める。"""
    if node is None:
        return []
    if isinstance(node, Group):
        return [
            condition
            for child in node.all_of or node.any_of or []
            for condition in _body_conditions(child)
        ]
    return [node] if node.field in (BODY, "*") else []


def _bounded(request: SearchRequest, notes: list[str]) -> tuple[int, int]:
    """`limit`・`max_chars` を上限に丸める（丸めたら注意書きを足す）。"""
    if request.limit < 1:
        raise _invalid([Violation(path="limit", rule="1 以上にしてください")])
    limit = request.limit
    if limit > LIMIT_MAX:
        limit = LIMIT_MAX
        notes.append(f"limit {request.limit} は上限 {LIMIT_MAX} に丸めました")
    max_chars = request.max_chars
    if max_chars > MAX_CHARS_LIMIT:
        max_chars = MAX_CHARS_LIMIT
        notes.append(f"max_chars {request.max_chars} は上限 {MAX_CHARS_LIMIT} に丸めました")
    return limit, max_chars


def _seen_ids(
    request: SearchRequest,
    seen: SeenStore,
    key: SessionKey | None,
    targets: list[Target],
    window: list[Hit],
) -> dict[str, set[str]]:
    """この会話で同じバージョンの本文を返却済みの文書の ID を、配信元ごとに引く。"""
    returns_body = request.view == "full" or BODY in request.fields
    cuts_body = request.sections is not None or request.lines is not None
    if not returns_body or request.repeat_seen or request.snippets is not None or cuts_body:
        return {}
    seen_ids: dict[str, set[str]] = {}
    for target in targets:
        versions = {
            hit.document.id: hit.document.version
            for hit in window
            if hit.target.source.id == target.source.id
        }
        seen_ids[target.source.id] = seen.returned(key, target.source.id, "body", versions)
    return seen_ids


def _hits(
    request: SearchRequest,
    loaded: list[tuple[int, Target, list[Document]]],
    body_conditions: list[Condition],
    fields: dict[str, FieldType],
    today: date,
    parse_store: ParseStore | None = None,
) -> list[Hit]:
    """条件に当たる文書を集める（`@matches` を使う呼び出しは本文の当たった行を数える）。"""
    counts_matches = MATCHES in request.fields or any(
        key.field == MATCHES for key in request.order_by or []
    )
    if parse_store is not None:
        loaded = [
            (index, target, narrow(
                    request.filter,
                    documents,
                    parse_store,
                    lambda node, document: match_filter(node, document, fields=fields, today=today),
                ),
            )
            for index, target, documents in loaded
        ]
    return [
        Hit(
            target,
            document,
            index,
            count_matches(document.body, body_conditions) if counts_matches else 0,
        )
        for index, target, documents in loaded
        for document in documents
        if match_filter(request.filter, document, fields=fields, today=today)
    ]


def _next_extras(seed: int | None, seen_exclusion: SeenExclusion | None) -> dict[str, int | str]:
    """`next_cursor` に入れる、続きの取得で使用し直す値を作る。"""
    extras: dict[str, int | str] = {}
    if seed is not None:
        extras["s"] = seed
    # 返却済みの除外は並びによらず、1 ページ目の時刻と除いた集まりのハッシュを入れる
    if seen_exclusion is not None:
        extras["t"] = seen_exclusion.since
        extras["h"] = seen_exclusion.digest
    return extras


def excluded_note(count: int) -> str:
    """既定の検索から除いた件数の知らせを作る。"""
    return f"既定の検索から {count} 件を除きました。include_excluded: true で取得できます"


def _exclude(
    request: SearchRequest, hits: list[Hit], fields: dict[str, FieldType], today: date
) -> tuple[list[Hit], int]:
    """当たった文書のうち `search_exclude` に該当する文書を除くか、印を付ける。"""
    conditions: dict[tuple[str, str], Condition | Group | None] = {}
    kept: list[Hit] = []
    excluded = 0
    for hit in hits:
        key = (hit.target.source.id, hit.document.kind)
        if key not in conditions:
            conditions[key] = exclusion_of(hit.target.source.table(hit.document.kind))
        if not is_excluded(hit.document, conditions[key], fields=fields, today=today):
            kept.append(hit)
        elif request.include_excluded:
            kept.append(dataclasses.replace(hit, excluded=True))
        else:
            excluded += 1
    return kept, excluded


def search_docs(
    request: SearchRequest,
    *,
    registry: SourceRegistry,
    store: DocumentStore,
    checker: DocumentChecker,
    seen: SeenStore,
    today: date | None = None,
    new_seed: Callable[[], int] | None = None,
) -> SearchResult:
    """`search_docs` の要求を処理して検索の結果を返す。"""
    today = today or datetime.now(UTC).astimezone().date()
    notes: list[str] = []
    targets = resolve_read_targets(
        registry=registry,
        source=request.source,
        ref=request.ref,
        worktree=request.worktree,
        cwd=request.cwd,
        outside_scope=request.outside_scope,
    )
    outside_scope = any(target.outside_scope for target in targets)
    loaded, schemas = load_targets(request, store, targets, notes)
    fields = known_fields(schemas)
    violations = check_filter(request, fields)
    if violations:
        raise _invalid(violations)
    limit, max_chars = _bounded(request, notes)
    body_conditions = _body_conditions(request.filter)
    hits, excluded = _exclude(
        request, _hits(
            request, loaded, body_conditions, fields, today, store.caches.files.store
        ), fields, today
    )
    if excluded:
        notes.append(excluded_note(excluded))
    key = SessionKey.of(request.session_id, request.agent_id)
    extras = cursor_extras(request.cursor) if request.cursor else None
    # 返却済みの除外は会話キーがある呼び出しだけで行う
    seen_exclusion = (
        exclude_seen(hits, seen, key, targets, extras)
        if request.exclude_seen and key is not None
        else None
    )
    hits = _after_seen_exclusion(hits, seen_exclusion, notes)
    multi = len(targets) >= MULTI_SOURCE_MIN
    result = SearchResult(
        total_count=len(hits),
        returned=0,
        view=request.view,
        per_source=per_source_counts(targets, hits) if multi else {},
        notes=notes,
        groups=group_counts(hits, request.group_by) if request.group_by else [],
        source_label=",".join(target.source.id for target in targets),
        outside_scope=outside_scope,
        excluded_count=excluded or None,
        seen_excluded_count=(seen_exclusion.count or None) if seen_exclusion else None,
    )
    if request.view == "count":
        return result
    seed = random_seed(request, extras, new_seed)
    ordered = ordered_hits(hits, request, seed)
    fingerprint = value_hash(request.model_dump(mode="json", exclude=FINGERPRINT_EXCLUDED))
    base = request.skip + (decode_cursor(request.cursor, fingerprint) if request.cursor else 0)
    window = ordered[base : base + limit]
    build = ItemBuild(
        request=request,
        store=store,
        multi=multi,
        field_chars=request.max_chars_per_field
        or (FIELD_CHARS_FULL if request.view == "full" else FIELD_CHARS_DEFAULT),
        cuts_body=request.sections is not None or request.lines is not None,
        body_conditions=body_conditions,
        seen_ids=_seen_ids(request, seen, key, targets, window),
    )
    page = fit_page(build, window, max_chars, notes)
    # 返す文書の間で、同じスクリプトの状態を走査し直さない
    stamps: ScriptStamps = {}
    for hit in page.used:
        notes.extend(
            f"{hit.document.id}: {violation.rule}（{violation.path}）"
            for violation in checker.check(hit.target, hit.document, on="read", stamps=stamps)
        )
    next_position = base + len(page.items)
    has_rest = next_position < len(ordered) and (
        page.truncated or len(window) == limit or len(page.items) < len(window)
    )
    if page.truncated:
        notes.append(_truncated_note(max_chars))
    # sections・lines の呼び出しは返却済みに記録しない
    if not build.cuts_body:
        _mark_returned(seen, key, targets, page.returned_bodies)
    return dataclasses.replace(
        result,
        returned=len(page.items),
        next_cursor=(
            encode_cursor(
                next_position - request.skip,
                fingerprint,
                extras=_next_extras(seed, seen_exclusion),
            )
            if has_rest
            else None
        ),
        seed=seed,
        truncated=page.truncated,
        items=page.items,
    )


def _after_seen_exclusion(
    hits: list[Hit], seen_exclusion: SeenExclusion | None, notes: list[str]
) -> list[Hit]:
    """返却済みを除いた該当を返し、除いた件数を注記に加える。"""
    if seen_exclusion is None:
        return hits
    if seen_exclusion.count:
        notes.append(seen_excluded_note(seen_exclusion.count))
    return seen_exclusion.hits


def _truncated_note(max_chars: int) -> str:
    """`max_chars` で打ち切ったことの注記を返す。"""
    return (
        f"max_chars {max_chars} で打ち切りました。cursor を指定して続きを取得するか、"
        "fields を絞るか view: ids で再取得してください"
    )


def _mark_returned(
    seen: SeenStore, key: SessionKey | None, targets: list[Target], returned: list[Hit]
) -> None:
    """本文を返した文書を、配信元ごとに返却済みとして記録する。"""
    for target in targets:
        documents = [hit.document for hit in returned if hit.target.source.id == target.source.id]
        seen.mark_returned(key, target.source.id, "body", documents)
