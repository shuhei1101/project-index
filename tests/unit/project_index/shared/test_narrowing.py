from __future__ import annotations

import pytest
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from project_index.shared.narrowing import (
    as_optional_str,
    as_yaml_list,
    as_yaml_object,
    is_dict,
    is_list,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param({"a": 1}, True, id="dict"),
        pytest.param(CommentedMap(), True, id="commented_map"),
        pytest.param([1], False, id="list"),
        pytest.param("a", False, id="str"),
        pytest.param(None, False, id="none"),
    ],
)
def test_is_dict(value: object, expected: bool) -> None:
    """辞書と辞書でない値（正常系）。"""
    # 実行
    judged = is_dict(value)
    # 検証
    assert judged is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param([1], True, id="list"),
        pytest.param(CommentedSeq(), True, id="commented_seq"),
        pytest.param((1,), False, id="tuple"),
        pytest.param({"a": 1}, False, id="dict"),
        pytest.param(None, False, id="none"),
    ],
)
def test_is_list(value: object, expected: bool) -> None:
    """配列と配列でない値（正常系）。"""
    # 実行
    judged = is_list(value)
    # 検証
    assert judged is expected


def test_as_yaml_object() -> None:
    """辞書は同じオブジェクト、辞書でない値は空の辞書（正常系）。"""
    # 準備
    value = {"a": 1}
    # 実行
    results = [as_yaml_object(item) for item in (value, [1], "a", None)]
    # 検証
    assert results[0] is value
    assert results[1:] == [{}, {}, {}]


def test_as_yaml_list() -> None:
    """配列は同じオブジェクト、配列でない値は空の配列（正常系）。"""
    # 準備
    value = [1]
    # 実行
    results = [as_yaml_list(item) for item in (value, {"a": 1}, "a", None)]
    # 検証
    assert results[0] is value
    assert results[1:] == [[], [], []]


def test_as_optional_str() -> None:
    """None と None でない値（正常系）。"""
    # 実行
    results = [as_optional_str(item) for item in (None, "a", 1)]
    # 検証
    assert results == [None, "a", "1"]
