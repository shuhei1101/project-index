from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.field_paths import (
    get_field,
    parse_field_path,
)
from project_index.shared.errors import InvalidArgumentError
from tests.conftest import dig

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_parse_field_path() -> None:
    """キーと位置（正常系）。"""
    # 実行
    result = parse_field_path("a.b[0][1].c")
    # 検証
    assert result == ["a", "b", 0, 1, "c"]


@pytest.mark.parametrize(
    "path", [pytest.param("a..b", id="empty-key"), pytest.param("a[x-y]", id="bad-index")]
)
def test_parse_field_path_when_invalid(path: str) -> None:
    """空のキーと数字でない位置（異常系）。"""
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        parse_field_path(path)
    assert exc_info.value.violations[0].path == path


def test_parse_field_path_when_selector() -> None:
    """全ての要素と真偽値のキーで選ぶ要素（正常系）。"""
    from project_index.features.documents.field_paths import ArraySelector

    # 実行
    results = [parse_field_path("tags[].name"), parse_field_path("tags[main].name")]
    # 検証
    assert results == [
        ["tags", ArraySelector(key=None), "name"],
        ["tags", ArraySelector(key="main"), "name"],
    ]


def test_parse_field_path_when_any_depth() -> None:
    """先頭の `**`（正常系）。"""
    from project_index.features.documents.field_paths import (
        AnyDepth,
        ArraySelector,
    )

    # 実行
    results = [parse_field_path("**.refs[]"), parse_field_path("**.a.b")]
    # 検証
    assert results == [
        [AnyDepth(), "refs", ArraySelector(key=None)],
        [AnyDepth(), "a", "b"],
    ]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("a.**.b", id="not-head"),
        pytest.param("**", id="alone"),
        pytest.param("**.**.b", id="twice"),
    ],
)
def test_parse_field_path_when_any_depth_misplaced(path: str) -> None:
    """先頭でない `**`・`**` だけ・2 つの `**`（異常系）。"""
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="記載方法が誤っています") as exc_info:
        parse_field_path(path)
    assert exc_info.value.violations[0].path == path


def test_get_field() -> None:
    """入れ子と位置（正常系）。"""
    # 準備
    data: YamlObject = {"a": {"b": [{"c": 1}]}}
    # 実行
    result = get_field(data, "a.b[0].c")
    # 検証
    assert result == 1


@pytest.mark.parametrize("path", ["a.x", "a.b[3].c", "a.b.c"])
def test_get_field_when_missing(path: str) -> None:
    """たどれない（正常系）。"""
    # 準備
    data: YamlObject = {"a": {"b": [{"c": 1}]}}
    # 実行
    result = get_field(data, path)
    # 検証
    assert result is None


def test_get_field_when_selector() -> None:
    """要素を選んで取り出す（正常系）。"""
    # 準備
    data: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "b"}, "c"]}
    # 実行
    results = [
        get_field(data, "tags[].name"),
        get_field(data, "tags[main].name"),
        get_field({"tags": "x"}, "tags[].name"),
    ]
    # 検証
    assert results == [["a", "b"], ["a"], None]


@pytest.mark.parametrize(
    ("data", "path", "expected"),
    [
        pytest.param(
            {
                "refs": [{"to": "a"}],
                "functions": [{"name": "f", "refs": [{"to": "b"}]}, {"name": "g"}],
                "meta": {"refs": [{"to": "c"}]},
            },
            "**.refs[]",
            [{"to": "a"}, {"to": "b"}, {"to": "c"}],
            id="elements",
        ),
        pytest.param(
            {
                "refs": [{"to": "a"}],
                "functions": [{"name": "f", "refs": [{"to": "b"}]}, {"name": "g"}],
                "meta": {"refs": [{"to": "c"}]},
            },
            "**.refs[].to",
            ["a", "b", "c"],
            id="items",
        ),
        pytest.param({"a": 1}, "**.refs[]", None, id="missing"),
    ],
)
def test_get_field_when_any_depth(data: YamlObject, path: str, expected: object) -> None:
    """どの深さの同じ名前の列も集める（正常系）。"""
    # 実行
    result = get_field(data, path)
    # 検証
    assert result == expected


def test_field_arrays() -> None:
    """最上位と入れ子の配列を元のまま返す（正常系）。"""
    from project_index.features.documents.field_paths import field_arrays

    # 準備
    data: YamlObject = {"refs": [1], "functions": [{"refs": [2]}, {"name": "g"}]}
    # 実行
    nested = field_arrays(data, "**.refs[]")
    top = field_arrays(data, "refs")
    nested[1].clear()
    # 検証
    assert nested == [[1], []]
    assert dig(data, "functions", 0, "refs") == []
    assert top == [[1]]


@pytest.mark.parametrize(
    ("data", "path"),
    [
        pytest.param({"refs": "x"}, "refs", id="not-list"),
        pytest.param({}, "**.refs[]", id="missing"),
    ],
)
def test_field_arrays_when_not_list(data: YamlObject, path: str) -> None:
    """配列でない・無い列（正常系）。"""
    from project_index.features.documents.field_paths import field_arrays

    # 実行
    result = field_arrays(data, path)
    # 検証
    assert result == []
