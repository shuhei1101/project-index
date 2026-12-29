"""検索の条件の検査。"""

from __future__ import annotations

import difflib
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from project_index.features.search.filters import (
    COMPARE_OPS,
    compile_regex,
    parse_compare_value,
    walk_conditions,
)
from project_index.features.search.types import Condition, Group, SearchRequest
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.search.fields import FieldType


NO_VALUE_OPS = ("exists", "not_exists")


MATCHES_FIELD = "@matches"


# `order_by` にだけ指定できる、種から決定する無作為の順の計算項目
RANDOM_FIELD = "@random"


SEED_MAX = 4294967295


CLOSE_FIELDS = 3


# 束が持つ `and`・`or`・`not` のうち、値を持たないキーの数（持つのは 1 つだけ）
GROUP_EMPTY_KEYS = 2


def _unknown_field(path: str, field: str, fields: Mapping[str, FieldType]) -> Violation:
    """知らない項目の違反を、近い項目を添えて作る。"""
    close = difflib.get_close_matches(field, list(fields), n=CLOSE_FIELDS)
    fix = (
        f"近い項目: {', '.join(close)}" if close else "describe で使用できる項目を確認してください"
    )
    return Violation(path=path, rule=f"知らない項目です（{field}）", fix=fix)


def _check_condition(
    condition: Condition, path: str, fields: Mapping[str, FieldType]
) -> list[Violation]:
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


def check_tree(
    node: Condition | Group, path: str, fields: Mapping[str, FieldType]
) -> list[Violation]:
    """条件の木の項目・値と、束のキーの数を確かめる。"""
    violations: list[Violation] = []
    for node_path, child in walk_conditions(node, path):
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


def check_filter(request: SearchRequest, fields: Mapping[str, FieldType]) -> list[Violation]:
    """条件・並べ替え・集計の項目と値が使えるかを確かめる。"""
    violations: list[Violation] = []
    if request.filter is not None:
        violations.extend(check_tree(request.filter, "filter", fields))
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
