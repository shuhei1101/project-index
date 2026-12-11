from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.field_write import (
    delete_field,
    resolve_array,
    set_field,
    set_field_at,
)
from project_index.shared.errors import InvalidArgumentError
from tests.conftest import dig

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_set_field() -> None:
    """途中の辞書を作る（正常系）。"""
    # 準備
    data: YamlObject = {}
    # 実行
    set_field(data, "a.b.c", 1)
    # 検証
    assert data == {"a": {"b": {"c": 1}}}


def test_set_field_when_append() -> None:
    """末尾へ追加（正常系）。"""
    # 準備
    data: YamlObject = {"a": [1]}
    # 実行
    set_field(data, "a[1]", 2)
    # 検証
    assert data == {"a": [1, 2]}


def test_set_field_when_type_mismatch() -> None:
    """途中が文字列（異常系）。"""
    # 準備
    data: YamlObject = {"a": "x"}
    # 実行・検証
    with pytest.raises(InvalidArgumentError):
        set_field(data, "a.b", 1)


def test_set_field_when_out_of_range() -> None:
    """飛んだ位置（異常系）。"""
    # 準備
    data: YamlObject = {"a": [1]}
    # 実行・検証
    with pytest.raises(InvalidArgumentError):
        set_field(data, "a[3]", 2)


def test_set_field_when_selector() -> None:
    """要素の選び方を含むパス（異常系）。"""
    # 準備
    data: YamlObject = {"tags": []}
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="`#` で始めて x-key の値で要素を指してください"):
        set_field(data, "tags[].name", "a")


def test_set_field_when_any_depth() -> None:
    """どの深さでもを含むパス（異常系）。"""
    # 準備
    data: YamlObject = {}
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="を含む項目のパスには書き込めません"):
        set_field(data, "**.refs", [])
    assert data == {}


def test_delete_field() -> None:
    """キーと位置（正常系）。"""
    # 準備
    data: YamlObject = {"a": {"b": 1}, "c": [1, 2]}
    # 実行
    key_deleted = delete_field(data, "a.b")
    index_deleted = delete_field(data, "c[0]")
    # 検証
    assert key_deleted is True
    assert index_deleted is True
    assert data == {"a": {}, "c": [2]}


def test_delete_field_when_missing() -> None:
    """無い値（正常系）。"""
    # 準備
    data: YamlObject = {}
    # 実行
    result = delete_field(data, "a.b")
    # 検証
    assert result is False
    assert data == {}


def test_delete_field_when_any_depth() -> None:
    """どの深さでもを含むパス（異常系）。"""
    # 準備
    data: YamlObject = {"refs": []}
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="を含む項目のパスは削除できません"):
        delete_field(data, "**.refs")
    assert data == {"refs": []}


def test_set_field_at() -> None:
    """`.` を含むキーへ書く（正常系）。"""
    # 準備
    data: YamlObject = {"notes": {"main.py の補足": "x"}}
    # 実行
    set_field_at(data, ["notes", "main.py の補足"], "y")
    # 検証
    assert data == {"notes": {"main.py の補足": "y"}}


_MODELS_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "models": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "properties": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


def _models_data() -> YamlObject:
    """`x-key` の配列 `models` を持つ内容を返す。"""
    return {
        "models": [
            {"name": "Row", "properties": ["a"]},
            {"name": "Col", "properties": ["b"]},
        ]
    }


def test_delete_field_when_ref_path() -> None:
    """参照の型の項目のパスで要素の中の項目を削除する（正常系）。"""
    # 準備
    data = _models_data()
    # 実行
    result = delete_field(data, "#models[Col].properties", schema=_MODELS_SCHEMA)
    # 検証
    assert result is True
    assert data == {
        "models": [
            {"name": "Row", "properties": ["a"]},
            {"name": "Col"},
        ]
    }


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("#models[Zzz].properties", id="missing_element"),
        pytest.param("#models[Row].missing", id="missing_key"),
    ],
)
def test_delete_field_when_ref_path_unresolved(path: str) -> None:
    """参照の型の項目のパスを解けない（異常系）。"""
    # 準備
    data = _models_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError):
        delete_field(data, path, schema=_MODELS_SCHEMA)
    assert data == _models_data()


def test_resolve_array() -> None:
    """参照の型の項目のパスで要素の中の配列を返す（正常系）。"""
    # 準備
    data = _models_data()
    # 実行
    result = resolve_array(data, _MODELS_SCHEMA, "#models[Row].properties", create=True)
    # 検証
    assert result is dig(data, "models", 0, "properties")


def test_resolve_array_when_plain_missing() -> None:
    """要素の選び方を含まないパスの項目が無い（正常系）。"""
    # 準備
    created: YamlObject = {}
    untouched: YamlObject = {}
    # 実行
    result_created = resolve_array(created, {}, "tags", create=True)
    result_untouched = resolve_array(untouched, {}, "tags", create=False)
    # 検証
    assert result_created == []
    assert created == {"tags": []}
    assert result_created is created["tags"]
    assert result_untouched is None
    assert untouched == {}


def test_resolve_array_when_index() -> None:
    """位置で指すパス（正常系）。"""
    # 準備
    data: YamlObject = {"functions": [{"refs": ["x"]}]}
    # 実行
    result = resolve_array(data, {}, "functions[0].refs", create=True)
    # 検証
    assert result is dig(data, "functions", 0, "refs")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("models[Row].properties", id="key_selector"),
        pytest.param("models[].properties", id="all_selector"),
        pytest.param("**.properties", id="any_depth"),
    ],
)
def test_resolve_array_when_selector(path: str) -> None:
    """`#` で始まらず要素の選び方を含むパス（異常系）。"""
    # 準備
    data = _models_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError):
        resolve_array(data, _MODELS_SCHEMA, path, create=True)
    assert data == _models_data()


def test_resolve_array_when_unresolved() -> None:
    """参照の型の項目のパスを解けない（異常系）。"""
    # 準備
    data = _models_data()
    # 実行・検証
    with pytest.raises(InvalidArgumentError):
        resolve_array(data, _MODELS_SCHEMA, "#models[Zzz].properties", create=True)
