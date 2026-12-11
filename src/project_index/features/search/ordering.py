"""検索の結果の並べ替えと集計。"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from project_index.features.search.fields import field_values
from project_index.features.search.filter_check import (
    RANDOM_FIELD,
)
from project_index.features.search.filters import (
    normalize,
)
from project_index.features.search.hits import (
    Hit,
    make_seed,
    random_order,
)
from project_index.features.search.items import MATCHES
from project_index.features.search.types import (
    Condition,
    GroupCount,
    OrderKey,
    SearchRequest,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


NONE_LABEL = "（なし）"


def _sort_value(hit: Hit, field: str) -> float | str | None:
    """並べ替えに使う値（比べられる型にそろえる。値が無ければ `None`）。"""
    if field == MATCHES:
        return float(hit.matches)
    values = field_values(hit.document, field)
    if not values:
        return None
    value = values[0]
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    if isinstance(value, bool | int | float):
        return float(value)
    return unicodedata.normalize("NFKC", str(value)).casefold()


def _order(hits: list[Hit], request: SearchRequest) -> list[Hit]:
    """`order_by` の順に並べる（値が無い文書は向きによらず末尾）。"""
    ordered = sorted(hits, key=lambda hit: (hit.source_index, hit.document.id))
    # 渡していないときは `id` の昇順
    keys = [OrderKey(field="id")] if request.order_by is None else request.order_by
    for key in reversed(keys):
        present = [hit for hit in ordered if _sort_value(hit, key.field) is not None]
        missing = [hit for hit in ordered if _sort_value(hit, key.field) is None]
        present.sort(
            key=lambda hit, field=key.field: (  # type: ignore[misc]
                isinstance(_sort_value(hit, field), str),
                _sort_value(hit, field),
            ),
            reverse=key.direction == "desc",
        )
        ordered = [*present, *missing]
    return ordered


def _id_ordered(ordered: list[Hit], request: SearchRequest) -> list[Hit]:
    """`order_by` が無く `filter` が `id` の `eq` の条件 1 つのときは、その `values` の順にする。"""
    condition = request.filter
    if (
        request.order_by is not None
        or not isinstance(condition, Condition)
        or condition.field != "id"
        or condition.op != "eq"
    ):
        return ordered
    position = {document_id: index for index, document_id in enumerate(condition.values)}
    return sorted(ordered, key=lambda hit: position.get(hit.document.id, len(position)))


def group_counts(hits: Sequence[Hit], field: str) -> list[GroupCount]:
    """正規化した値ごとの件数を、件数の降順・値の昇順で返す。"""
    # 正規化した値 → 元の表記 → その表記が付いた文書の番号
    spellings: dict[str, dict[str, set[int]]] = {}
    for number, hit in enumerate(hits):
        values = field_values(hit.document, field) or [NONE_LABEL]
        for value in dict.fromkeys(str(item) for item in values):
            spellings.setdefault(normalize(value), {}).setdefault(value, set()).add(number)
    groups: list[GroupCount] = []
    for per_spelling in spellings.values():
        # 付いた文書が最も多い表記で返す（同数なら値の昇順で先のもの）
        shown = min(per_spelling, key=lambda value: (-len(per_spelling[value]), value))
        # 1 つの文書に付いた表記違いの値は 1 件と数える
        documents = set[int]().union(*per_spelling.values())
        groups.append(GroupCount(value=shown, count=len(documents)))
    return sorted(groups, key=lambda group: (-group.count, group.value))


def random_seed(
    request: SearchRequest, extras: dict[str, int | str] | None, new_seed: Callable[[], int] | None
) -> int | None:
    """無作為の並びの種を、`seed`・`cursor` の種・作った種の順で決める（無作為の並びでなければ `None`）。"""
    if [key.field for key in request.order_by or []] != [RANDOM_FIELD]:
        return None
    if request.seed is not None:
        return request.seed
    saved = (extras or {}).get("s")
    # 続きの取得は 1 ページ目の種で並べる
    if isinstance(saved, int):
        return saved
    return (new_seed or make_seed)()


def ordered_hits(hits: list[Hit], request: SearchRequest, seed: int | None) -> list[Hit]:
    """種が無ければ指定の順、種があれば無作為の順に並べた該当を返す。"""
    if seed is None:
        return _id_ordered(_order(hits, request), request)
    return random_order(hits, seed)
