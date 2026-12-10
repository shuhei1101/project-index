"""検索の条件の確かめと照合。"""

from __future__ import annotations

import difflib
import operator
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError

from project_index.features.search.fields import NO_COLUMNS, as_datetime, field_values, known_fields
from project_index.features.search.types import Condition, Group, SearchRequest
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject

COMPARE_OPS = ("gt", "gte", "lt", "lte")
NO_VALUE_OPS = ("exists", "not_exists")
MATCHES_FIELD = "@matches"
# `order_by` にだけ指定できる、種から決定する無作為の順の計算項目
RANDOM_FIELD = "@random"
SEED_MAX = 4294967295
RELATIVE_DAYS = re.compile(r"^(?P<sign>[+-])(?P<days>\d+)d$")
CLOSE_FIELDS = 3
# 束が持つ `and`・`or`・`not` のうち、値を持たないキーの数（持つのは 1 つだけ）
GROUP_EMPTY_KEYS = 2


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


def parse_compare_value(value: str, field_type: str, *, today: date) -> datetime | float | str:
    """条件の値を項目の型で解釈する。"""
    try:
        if field_type == "date":
            if value == "today":
                return _midnight(today)
            if relative := RELATIVE_DAYS.match(value):
                days = int(relative.group("days"))
                return _midnight(
                    today + timedelta(days=days if relative.group("sign") == "+" else -days)
                )
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        if field_type == "number":
            return float(value)
    except ValueError as error:
        msg = f"{value} を {field_type} として読み込めません"
        raise ValueError(msg) from error
    return value


def _walk(node: Condition | Group, path: str) -> list[tuple[str, Condition | Group]]:
    """条件の木をたどり、(引数のパス, 節) を上から並べる。"""
    nodes: list[tuple[str, Condition | Group]] = [(path, node)]
    if isinstance(node, Group):
        for key, children in (("and", node.all_of), ("or", node.any_of)):
            for index, child in enumerate(children or []):
                nodes.extend(_walk(child, f"{path}.{key}[{index}]"))
        if node.not_ is not None:
            nodes.extend(_walk(node.not_, f"{path}.not"))
    return nodes


def _unknown_field(path: str, field: str, fields: Mapping[str, str]) -> Violation:
    """知らない項目の違反を、近い項目を添えて作る。"""
    close = difflib.get_close_matches(field, list(fields), n=CLOSE_FIELDS)
    fix = (
        f"近い項目: {', '.join(close)}" if close else "describe で使用できる項目を確認してください"
    )
    return Violation(path=path, rule=f"知らない項目です（{field}）", fix=fix)


def _check_condition(condition: Condition, path: str, fields: Mapping[str, str]) -> list[Violation]:
    """条件 1 つの項目と値を確かめる。"""
    violations: list[Violation] = []
    if condition.field == MATCHES_FIELD:
        # 文書ごとの数なので、条件ではなく fields・order_by に渡す
        return [
            Violation(
                path=f"{path}.field",
                rule="@matches は条件に使用できません",
                fix="fields か order_by に指定してください",
            )
        ]
    if condition.field not in fields:
        violations.append(_unknown_field(f"{path}.field", condition.field, fields))
    if condition.op in NO_VALUE_OPS:
        return violations
    if not condition.values:
        violations.append(
            Violation(
                path=f"{path}.values",
                rule="値が 1 つ以上要ります",
                fix="values に値を指定してください",
            )
        )
    for index, value in enumerate(condition.values):
        if condition.op == "regex":
            try:
                compile_regex(value, case_sensitive=condition.case_sensitive)
            except re.error as error:
                violations.append(
                    Violation(
                        path=f"{path}.values[{index}]",
                        rule=f"正規表現として読み込めません（{error}）",
                    )
                )
        elif condition.op in COMPARE_OPS and condition.field in fields:
            try:
                parse_compare_value(
                    value, fields[condition.field], today=datetime.now(UTC).astimezone().date()
                )
            except ValueError as error:
                violations.append(
                    Violation(
                        path=f"{path}.values[{index}]",
                        rule=str(error),
                        fix=f"{fields[condition.field]} の値にしてください",
                    )
                )
    return violations


def _check_tree(node: Condition | Group, path: str, fields: Mapping[str, str]) -> list[Violation]:
    """条件の木の項目・値と、束のキーの数を確かめる。"""
    violations: list[Violation] = []
    for node_path, child in _walk(node, path):
        if isinstance(child, Condition):
            violations.extend(_check_condition(child, node_path, fields))
        elif [child.all_of, child.any_of, child.not_].count(None) != GROUP_EMPTY_KEYS:
            violations.append(
                Violation(
                    path=node_path,
                    rule="and・or・not のどれか 1 つだけを持ってください",
                    fix="条件を and・or・not の中に並べてください",
                )
            )
    return violations


def check_filter(request: SearchRequest, fields: Mapping[str, str]) -> list[Violation]:
    """条件・並べ替え・集計の項目と値が使えるかを確かめる。"""
    violations: list[Violation] = []
    if request.filter is not None:
        violations.extend(_check_tree(request.filter, "filter", fields))
    for index, key in enumerate(request.order_by or []):
        # `@random` は使える項目に入れず、_check_random だけで確かめる
        if key.field != RANDOM_FIELD and key.field not in fields:
            violations.append(_unknown_field(f"order_by[{index}].field", key.field, fields))
    if request.group_by == MATCHES_FIELD:
        violations.append(
            Violation(
                path="group_by",
                rule="@matches は集計に使用できません",
                fix="fields か order_by に指定してください",
            )
        )
    elif request.group_by not in (None, RANDOM_FIELD) and request.group_by not in fields:
        violations.append(_unknown_field("group_by", request.group_by, fields))
    violations.extend(_check_body_range(request))
    violations.extend(_check_random(request))
    return violations


def _check_random(request: SearchRequest) -> list[Violation]:
    """無作為の並び（`@random`）と種（`seed`）の指定を確かめる。"""
    violations: list[Violation] = []
    keys = [key.field for key in request.order_by or []]
    # `@random` をほかのキーと並べると、後ろのキーが意味を持たない
    if RANDOM_FIELD in keys and len(keys) >= 2:  # noqa: PLR2004
        violations.append(
            Violation(
                path="order_by",
                rule="@random はほかのキーと並べられません",
                fix="order_by を [{field: @random}] だけにしてください",
            )
        )
    if request.group_by == RANDOM_FIELD:
        violations.append(
            Violation(
                path="group_by",
                rule="@random は order_by にだけ指定できます",
                fix="order_by: [{field: @random}] に指定してください",
            )
        )
    violations.extend(
        Violation(
            path="fields",
            rule="@random は order_by にだけ指定できます",
            fix="order_by: [{field: @random}] に指定してください",
        )
        for name in request.fields
        if name == RANDOM_FIELD
    )
    if request.seed is None:
        return violations
    # 種は無作為の並びのときだけ意味を持つ
    if keys != [RANDOM_FIELD]:
        violations.append(
            Violation(
                path="seed",
                rule="seed は order_by: [{field: @random}] のときだけ指定できます",
                fix="order_by を [{field: @random}] にするか seed を省いてください",
            )
        )
    elif not 0 <= request.seed <= SEED_MAX:
        violations.append(
            Violation(
                path="seed",
                rule=f"seed は 0〜{SEED_MAX} で指定してください",
                fix=f"0〜{SEED_MAX} の整数を指定するか seed を省いてください",
            )
        )
    return violations


def _check_body_range(request: SearchRequest) -> list[Violation]:
    """本文の一部を返す引数（sections・lines）の組み合わせを確かめる。"""
    violations: list[Violation] = []
    if request.sections is not None and request.lines is not None:
        violations.append(
            Violation(
                path="sections",
                rule="sections と lines は同時に指定できません",
                fix="どちらか一方にしてください",
            )
        )
    if request.view != "full" and (request.sections is not None or request.lines is not None):
        violations.append(
            Violation(
                path="sections" if request.sections is not None else "lines",
                rule="view: full のときだけ指定できます",
                fix="view に full を指定してください",
            )
        )
    return violations


def _text(value: object) -> str:
    """比べる値を文字列にする。"""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _comparable(value: object, field_type: str) -> datetime | float | str | None:
    """文書の値を項目の型にそろえる（そろえられなければ `None`）。"""
    if field_type == "date":
        parsed = as_datetime(value)
        if parsed is None:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if field_type == "number":
        # 数・真偽値・文字列のほかは数にできない
        if not isinstance(value, int | float | str):
            return None
        try:
            return float(value)
        except ValueError:
            return None
    return _text(value)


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
    op: str, values: list[object], expected: str, field_type: str, today: date
) -> bool:
    """`gt`・`gte`・`lt`・`lte` の比べる値 1 つが、文書の値のどれかに当たるかを返す。"""
    target = parse_compare_value(expected, field_type, today=today)
    for value in values:
        current = _comparable(value, field_type)
        # 文書の値と比べる値は、同じ項目の型でそろえてある
        if current is not None and COMPARATORS[op](current, target):
            return True
    return False


def _test(
    condition: Condition, values: list[object], expected: str, field_type: str, today: date
) -> bool:
    """比べる値 1 つが、文書の値の並びのどれかに当たるかを返す。"""
    op = condition.op
    if op == "regex":
        pattern = compile_regex(expected, case_sensitive=condition.case_sensitive)
        # パターンには正規化をかけず、区別しないときは文書の値だけを NFKC にする
        return any(pattern.search(_nfkc_unless(condition, _text(value))) for value in values)
    if op in COMPARE_OPS:
        return _test_compare(op, values, expected, field_type, today)
    fold: Callable[[str], str] = _same if condition.case_sensitive else normalize
    wanted = fold(expected)
    texts = [fold(_text(value)) for value in values]
    if op == "glob":
        return any(PurePosixPath(text).full_match(wanted) for text in texts)
    # ne・not_contains は eq・contains の否定
    positive = NEGATED.get(op, op)
    found = any(TEXT_CHECKS[positive](text, wanted) for text in texts)
    return not found if op in NEGATED else found


def _match_condition(
    condition: Condition,
    document: Document,
    fields: Mapping[str, str],
    today: date,
    columns: Mapping[str, str],
) -> bool:
    """条件 1 つに当たるかを判定する。"""
    values = field_values(document, condition.field, columns=columns)
    if condition.op == "exists":
        return bool(values)
    if condition.op == "not_exists":
        return not values
    field_type = fields.get(condition.field, "string")
    results = (
        _test(condition, values, expected, field_type, today) for expected in condition.values
    )
    return all(results) if condition.match == "all" else any(results)


def match_filter(
    node: Condition | Group | None,
    document: Document,
    *,
    fields: Mapping[str, str],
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


# 条件の木の型（`and`・`or`・`not` のどれかを持てば束、それ以外は条件 1 つ）
_GROUP_KEYS = ("and", "or", "not")
# 既定の検索から除く条件に使えない項目（本文・全項目）。`@` で始まる計算項目も使えない
_UNEXCLUDABLE_FIELDS = ("body", "*")


def _parse_tree(value: object) -> Condition | Group:
    """設定の値を条件の木の型として読む（読めなければ `ValidationError` を送る）。"""
    if isinstance(value, dict) and any(key in value for key in _GROUP_KEYS):
        return TypeAdapter(Group).validate_python(value)
    return TypeAdapter(Condition).validate_python(value)


def check_exclusion(value: object, path: str, *, fields: Mapping[str, str]) -> list[Violation]:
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
    violations = _check_tree(node, path, fields)
    for node_path, child in _walk(node, path):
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


def search_exclude_violations(value: object, path: str, schema: YamlObject) -> list[Violation]:
    """行のスキーマから使用できる項目を作り、`search_exclude` の違反を返す。"""
    return check_exclusion(value, path, fields=known_fields([schema]))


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
    fields: Mapping[str, str],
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
