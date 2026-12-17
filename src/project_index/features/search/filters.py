"""検索の条件の確かめと照合。"""

from __future__ import annotations

import operator
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, assert_never

from project_index.features.search.fields import NO_COLUMNS, as_datetime, field_values
from project_index.features.search.types import Condition, Group

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType

COMPARE_OPS = ("gt", "gte", "lt", "lte")
# 比べる値を持つ演算子（`exists`・`not_exists` を除く `Condition.op`）
type ValueOp = Literal[
    "eq",
    "ne",
    "prefix",
    "suffix",
    "contains",
    "not_contains",
    "regex",
    "glob",
    "gt",
    "gte",
    "lt",
    "lte",
]
RELATIVE_DAYS = re.compile(r"^(?P<sign>[+-])(?P<days>\d+)d$")


def normalize(text: str) -> str:
    """NFKC と `casefold` をした文字列にする。"""
    return unicodedata.normalize("NFKC", text).casefold()


def compile_regex(value: str, *, case_sensitive: bool) -> re.Pattern[str]:
    """`regex` の値を、各行に当たる正規表現にする。"""
    # ^・$ を各行の先頭・末尾に当てる。大文字小文字を区別しないときは IGNORECASE を加える
    flags = re.MULTILINE if case_sensitive else re.MULTILINE | re.IGNORECASE
    return re.compile(value, flags)


def _midnight(day: date) -> datetime:
    """日付の 0 時（UTC）にする。"""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _parse_date(value: str, today: date) -> datetime:
    """日付の比べる値（`today`・`±{n}d`・ISO 8601）を日時にする。"""
    if value == "today":
        return _midnight(today)
    if relative := RELATIVE_DAYS.match(value):
        days = int(relative.group("days"))
        return _midnight(today + timedelta(days=days if relative.group("sign") == "+" else -days))
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_compare_value(
    value: str, field_type: FieldType, *, today: date
) -> datetime | float | str:
    """条件の値を項目の型で解釈する。"""
    try:
        match field_type:
            case "date":
                return _parse_date(value, today)
            case "number":
                return float(value)
            case "string" | "boolean" | "array" | "object":
                return value
            case _:
                assert_never(field_type)
    except ValueError as error:
        msg = f"{value} を {field_type} として読み込めません"
        raise ValueError(msg) from error


def walk_conditions(node: Condition | Group, path: str) -> list[tuple[str, Condition | Group]]:
    """条件の木をたどり、(引数のパス, 節) を上から並べる。"""
    nodes: list[tuple[str, Condition | Group]] = [(path, node)]
    if isinstance(node, Group):
        for key, children in (("and", node.all_of), ("or", node.any_of)):
            for index, child in enumerate(children or []):
                nodes.extend(walk_conditions(child, f"{path}.{key}[{index}]"))
        if node.not_ is not None:
            nodes.extend(walk_conditions(node.not_, f"{path}.not"))
    return nodes


def _text(value: object) -> str:
    """比べる値を文字列にする。"""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _as_number(value: object) -> float | None:
    """文書の値を数にする（数にできなければ `None`）。"""
    # 数・真偽値・文字列のほかは数にできない
    if not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _comparable(value: object, field_type: FieldType) -> datetime | float | str | None:
    """文書の値を項目の型にそろえる（そろえられなければ `None`）。"""
    match field_type:
        case "date":
            parsed = as_datetime(value)
            if parsed is None:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        case "number":
            return _as_number(value)
        case "string" | "boolean" | "array" | "object":
            return _text(value)
        case _:
            assert_never(field_type)


def _same(text: str) -> str:
    """文字列をそのまま返す（大文字小文字を区別する比べ方）。"""
    return text


# 否定の演算子と、その否定の元の演算子
NEGATED = {"ne": "eq", "not_contains": "contains"}
# 文字列の演算子ごとの判定（文書の値, 比べる値）
TEXT_CHECKS: dict[str, Callable[[str, str], bool]] = {
    "eq": operator.eq,
    "prefix": str.startswith,
    "suffix": str.endswith,
    "contains": lambda text, wanted: wanted in text,
}
# 大小の演算子ごとの判定（文書の値, 比べる値）
COMPARATORS: dict[str, Callable[[datetime | float | str, datetime | float | str], bool]] = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


def _nfkc_unless(condition: Condition, text: str) -> str:
    """区別しない条件なら NFKC にした文字列を返す。"""
    return text if condition.case_sensitive else unicodedata.normalize("NFKC", text)


def _test_compare(
    op: str, values: list[object], expected: str, field_type: FieldType, today: date
) -> bool:
    """`gt`・`gte`・`lt`・`lte` の比べる値 1 つが、文書の値のどれかに当たるかを返す。"""
    target = parse_compare_value(expected, field_type, today=today)
    for value in values:
        current = _comparable(value, field_type)
        # 文書の値と比べる値は、同じ項目の型でそろえてある
        if current is not None and COMPARATORS[op](current, target):
            return True
    return False


def _folded(condition: Condition, values: list[object], expected: str) -> tuple[list[str], str]:
    """文書の値と比べる値を、条件の大文字小文字の扱いでそろえる。"""
    fold: Callable[[str], str] = _same if condition.case_sensitive else normalize
    return [fold(_text(value)) for value in values], fold(expected)


def _test_text(condition: Condition, values: list[object], expected: str, op: str) -> bool:
    """文字列の演算子 1 つで、比べる値が文書の値のどれかに当たるかを返す。"""
    texts, wanted = _folded(condition, values, expected)
    return any(TEXT_CHECKS[op](text, wanted) for text in texts)


def _test(
    condition: Condition,
    op: ValueOp,
    values: list[object],
    expected: str,
    field_type: FieldType,
    today: date,
) -> bool:
    """比べる値 1 つが、文書の値の並びのどれかに当たるかを返す。"""
    match op:
        case "regex":
            pattern = compile_regex(expected, case_sensitive=condition.case_sensitive)
            # パターンには正規化をかけず、区別しないときは文書の値だけを NFKC にする
            return any(pattern.search(_nfkc_unless(condition, _text(value))) for value in values)
        case "gt" | "gte" | "lt" | "lte":
            return _test_compare(op, values, expected, field_type, today)
        case "glob":
            texts, wanted = _folded(condition, values, expected)
            return any(PurePosixPath(text).full_match(wanted) for text in texts)
        case "eq" | "prefix" | "suffix" | "contains":
            return _test_text(condition, values, expected, op)
        case "ne" | "not_contains":
            # ne・not_contains は eq・contains の否定
            return not _test_text(condition, values, expected, NEGATED[op])
        case _:
            assert_never(op)


def _match_condition(
    condition: Condition,
    document: Document,
    fields: Mapping[str, FieldType],
    today: date,
    columns: Mapping[str, str],
) -> bool:
    """条件 1 つに当たるかを判定する。"""
    values = field_values(document, condition.field, columns=columns)
    match condition.op:
        case "exists":
            return bool(values)
        case "not_exists":
            return not values
        case op:
            field_type = fields.get(condition.field, "string")
            results = (
                _test(condition, op, values, expected, field_type, today)
                for expected in condition.values
            )
            return all(results) if condition.match == "all" else any(results)


def match_filter(
    node: Condition | Group | None,
    document: Document,
    *,
    fields: Mapping[str, FieldType],
    today: date,
    columns: Mapping[str, str] = NO_COLUMNS,
) -> bool:
    """文書が条件の木に当たるかを判定する。"""
    if node is None:
        return True
    if isinstance(node, Group):
        # 束の子は同じ文書・同じ対応付けで照合する
        def match(child: Condition | Group) -> bool:
            return match_filter(child, document, fields=fields, today=today, columns=columns)

        if node.all_of is not None:
            return all(match(child) for child in node.all_of)
        if node.any_of is not None:
            return any(match(child) for child in node.any_of)
        if node.not_ is not None:
            return not match(node.not_)
        return True
    return _match_condition(node, document, fields, today, columns)


def match_words(document: Document, words: Sequence[str]) -> bool:
    """空白で区切った語を全て含む文書かを判定する。"""
    haystack = "\n".join(
        normalize(_text(value)) for value in [*field_values(document, "*"), document.id]
    )
    return all(word in haystack for word in words)
