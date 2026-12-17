from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.search.filter_check import check_filter
from project_index.features.search.types import Condition, Group, LineRange, OrderKey, SearchRequest

if TYPE_CHECKING:
    from project_index.features.search.fields import FieldType

FIELDS: dict[str, FieldType] = {
    "tags": "array",
    "name": "string",
    "updated": "date",
    "@path": "string",
    "@matches": "number",
}


def test_check_filter_when_group_keys() -> None:
    """束のキーが 2 つ（異常系）。"""
    # 準備
    node = Group.model_validate(
        {
            "and": [{"field": "name", "op": "eq", "values": ["a"]}],
            "not": {"field": "tags", "op": "eq", "values": ["x"]},
        }
    )
    request = SearchRequest(filter=node)
    # 実行
    violations = check_filter(request, FIELDS)
    # 検証
    assert [(violation.path, violation.rule) for violation in violations] == [
        ("filter", "and・or・not のどれか 1 つだけを持ってください")
    ]


def test_check_filter_when_not_child() -> None:
    """`not` の下の知らない項目（異常系）。"""
    # 準備
    node = Group.model_validate({"not": {"field": "nmae", "op": "eq", "values": ["x"]}})
    request = SearchRequest(filter=node)
    # 実行
    violations = check_filter(request, FIELDS)
    # 検証
    assert [violation.path for violation in violations] == ["filter.not.field"]


def test_check_filter_when_array_item_key_dotted() -> None:
    """配列の中のキーを `.` で指した項目の候補（異常系）。"""
    # 準備
    fields: dict[str, FieldType] = {**FIELDS, "uses": "array", "uses[].id": "string"}
    request = SearchRequest(
        filter=Condition(field="uses.id", op="eq", values=["compare"]), group_by="uses.id"
    )
    # 実行
    violations = check_filter(request, fields)
    # 検証
    assert [(violation.path, violation.rule) for violation in violations] == [
        ("filter.field", "知らない項目です（uses.id）"),
        ("group_by", "知らない項目です（uses.id）"),
    ]
    assert all("uses[].id" in (violation.fix or "") for violation in violations)


def test_check_filter_when_matches() -> None:
    """`@matches` を条件に使う（異常系）。"""
    # 準備
    in_filter = SearchRequest(filter=Condition(field="@matches", op="gt", values=["1"]))
    in_order_by = SearchRequest(order_by=[OrderKey(field="@matches")])
    # 実行
    filter_violations = check_filter(in_filter, FIELDS)
    order_by_violations = check_filter(in_order_by, FIELDS)
    # 検証
    assert [violation.path for violation in filter_violations] == ["filter.field"]
    assert order_by_violations == []


def test_check_filter_when_body_range() -> None:
    """本文の範囲の引数の組み合わせ（異常系）。"""
    # 準備
    both = SearchRequest(view="full", sections=["a"], lines=LineRange(offset=1))
    not_full = SearchRequest(view="summary", sections=["a"])
    # 実行
    both_violations = check_filter(both, FIELDS)
    not_full_violations = check_filter(not_full, FIELDS)
    # 検証
    assert [(violation.path, violation.rule) for violation in both_violations] == [
        ("sections", "sections と lines は同時に指定できません")
    ]
    assert [(violation.path, violation.rule) for violation in not_full_violations] == [
        ("sections", "view: full のときだけ指定できます")
    ]


def test_check_filter_when_random() -> None:
    """`@random` と `seed` の誤った指定（異常系）。"""
    # 準備
    with_other_key = SearchRequest(order_by=[OrderKey(field="@random"), OrderKey(field="name")])
    seed_without_random = SearchRequest(seed=7)
    grouped = SearchRequest(group_by="@random")
    negative_seed = SearchRequest(order_by=[OrderKey(field="@random")], seed=-1)
    too_large_seed = SearchRequest(order_by=[OrderKey(field="@random")], seed=4294967296)
    valid = SearchRequest(order_by=[OrderKey(field="@random")], seed=7)
    # 実行
    with_other_key_violations = check_filter(with_other_key, FIELDS)
    seed_without_random_violations = check_filter(seed_without_random, FIELDS)
    grouped_violations = check_filter(grouped, FIELDS)
    negative_seed_violations = check_filter(negative_seed, FIELDS)
    too_large_seed_violations = check_filter(too_large_seed, FIELDS)
    valid_violations = check_filter(valid, FIELDS)
    # 検証
    assert [violation.path for violation in with_other_key_violations] == ["order_by"]
    assert [violation.path for violation in seed_without_random_violations] == ["seed"]
    assert [violation.path for violation in grouped_violations] == ["group_by"]
    assert [violation.path for violation in negative_seed_violations] == ["seed"]
    assert [violation.path for violation in too_large_seed_violations] == ["seed"]
    assert valid_violations == []
