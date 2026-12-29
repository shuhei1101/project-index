from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.write.apply import apply_operation
from project_index.features.write.operations import (
    CreateOp,
    ReplaceOp,
    TextEdit,
    UpdateOp,
)
from project_index.shared.errors import InvalidArgumentError

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_apply_operation() -> None:
    """部分更新の組み合わせ（正常系）。"""
    # 準備
    current: YamlObject = {"a": {"b": 1, "c": 2}, "tags": ["a", "b"], "d": "x"}
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        set={"a": {"b": 9}},
        unset=["d"],
        add_to={"tags": ["c"]},
        remove_from={"tags": ["a"]},
    )
    # 実行
    result = apply_operation(current, operation)
    # 検証
    assert result == {"a": {"b": 9, "c": 2}, "tags": ["b", "c"]}
    assert current == {"a": {"b": 1, "c": 2}, "tags": ["a", "b"], "d": "x"}


def test_apply_operation_when_text_edit_ambiguous() -> None:
    """一致が 2 か所（異常系）。"""
    # 準備
    current = {"description": "aXbXc"}
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        text_edits=[TextEdit(field="description", old="X", new="Y")],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(current, operation)
    assert exc_info.value.violations[0].path == "text_edits[0].old"
    assert "2" in exc_info.value.violations[0].fix


def test_apply_operation_when_replace() -> None:
    """置き換え（正常系）。"""
    # 準備
    operation = ReplaceOp(op="replace", id="doc-1", expected_version="v1", data={"a": 3})
    # 実行
    result = apply_operation({"a": 1, "b": 2}, operation)
    # 検証
    assert result == {"a": 3}


def test_apply_operation_when_body() -> None:
    """@body を要素に当てない（正常系）。"""
    # 準備
    create = CreateOp(
        op="create", kind="notes", data={"id": "n2", "path": "n2.md", "@body": "本文"}
    )
    update = UpdateOp(
        op="update",
        id="n1",
        expected_version="v1",
        set={"@body": "x"},
        text_edits=[TextEdit(field="@body", old="a", new="b")],
    )
    # 実行
    created = apply_operation(None, create)
    updated = apply_operation({"id": "n1", "path": "n1.md"}, update)
    # 検証
    assert created == {"id": "n2", "path": "n2.md"}
    assert updated == {"id": "n1", "path": "n1.md"}


_FUNCTIONS_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "functions": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "process": {"type": "string"}},
            },
        },
    },
}


def test_apply_operation_when_text_edit_ref_path() -> None:
    """参照の型の項目のパスで配列の要素の中を置き換える（正常系）。"""
    # 準備
    current: YamlObject = {
        "functions": [
            {"name": "load", "process": "a書き出す"},
            {"name": "save", "process": "a書き出す"},
            {"name": "save", "process": "a書き出す"},
        ]
    }
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        text_edits=[TextEdit(field="#functions[save#2].process", old="書き出す", new="保存する")],
    )
    # 実行
    result = apply_operation(current, operation, schema=_FUNCTIONS_SCHEMA)
    # 検証
    assert result == {
        "functions": [
            {"name": "load", "process": "a書き出す"},
            {"name": "save", "process": "a書き出す"},
            {"name": "save", "process": "a保存する"},
        ]
    }


def test_apply_operation_when_text_edit_ref_path_unresolved() -> None:
    """参照の型の項目のパスが要素を指せない（異常系）。"""
    # 準備
    current: YamlObject = {"functions": [{"name": "load", "process": "a"}]}
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        text_edits=[TextEdit(field="#functions[missing].process", old="a", new="b")],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="操作を適用できません") as exc_info:
        apply_operation(current, operation, schema=_FUNCTIONS_SCHEMA)
    violation = exc_info.value.violations[0]
    assert violation.path == "text_edits[0].field"
    _assert_field_fix(violation.fix)


def _assert_field_fix(fix: str) -> None:
    """`text_edits[{n}].field` の違反の `fix` が、項目のパスの指し方の 3 つの案内を持つことを確認する。"""
    # `x-key` の値で指す書き方
    assert "#functions[save].process" in fix
    # 位置で指す書き方
    assert "flows[35].expected[2]" in fix
    # 配列・オブジェクトそのものを書き換える操作
    assert "`set`・`add_to`・`remove_from`" in fix


def _functions_content() -> YamlObject:
    """`x-key` の配列 `functions` が `load`・`save`・`save` の内容を返却する。"""
    return {
        "functions": [
            {"name": "load", "process": "a書き出す"},
            {"name": "save", "process": "a書き出す"},
            {"name": "save", "process": "a書き出す"},
        ]
    }


def test_apply_operation_when_text_edit_not_string() -> None:
    """文字列でない項目を指す（異常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        text_edits=[TextEdit(field="functions[save].process", old="書き出す", new="保存する")],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="操作を適用できません") as exc_info:
        apply_operation(_functions_content(), operation, schema=_FUNCTIONS_SCHEMA)
    violation = exc_info.value.violations[0]
    assert violation.path == "text_edits[0].field"
    assert violation.rule == "文字列ではない項目は置き換えられません"
    _assert_field_fix(violation.fix)


def test_apply_operation_when_text_edit_path_invalid() -> None:
    """# で始まらない項目のパスの記載方法の誤り（異常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        text_edits=[TextEdit(field="functions[send-form].process", old="書き出す", new="保存する")],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="操作を適用できません") as exc_info:
        apply_operation(_functions_content(), operation, schema=_FUNCTIONS_SCHEMA)
    violation = exc_info.value.violations[0]
    assert violation.path == "text_edits[0].field"
    assert "記載方法が誤っています" in violation.rule
    _assert_field_fix(violation.fix)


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


def _models_content() -> YamlObject:
    """`x-key` の配列 `models` を持つ内容を返す。"""
    return {
        "models": [
            {"name": "Row", "properties": ["a"]},
            {"name": "Col", "properties": ["b"]},
        ]
    }


def test_apply_operation_when_add_to_ref_path() -> None:
    """参照の型の項目のパスで要素の中の配列へ追加・削除する（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        add_to={"#models[Row].properties": ["c"]},
        remove_from={"#models[Row].properties": ["a"]},
    )
    # 実行
    result = apply_operation(_models_content(), operation, schema=_MODELS_SCHEMA)
    # 検証
    assert result == {
        "models": [
            {"name": "Row", "properties": ["c"]},
            {"name": "Col", "properties": ["b"]},
        ]
    }


_SET_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "models": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "label": {"type": "string"},
                    "kind": {"type": "string"},
                    "meta": {"type": "object"},
                },
            },
        },
        "notes": {"type": "object", "additionalProperties": {"type": "string"}},
    },
}


def _set_content() -> YamlObject:
    """`#` で始まる `set` のキーのテストに使う内容を返す。"""
    return {
        "models": [
            {"name": "Row", "meta": {"x": 1}},
            {"name": "Col"},
        ],
        "notes": {"main": "a"},
    }


def test_apply_operation_when_set_ref_path() -> None:
    """`#` で始まる `set` のキーで要素へキーを追加・マージする（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        set={
            "#models[Col].label": "l",
            "#models[Row].meta": {"y": 2},
            "#notes[a.b]": "v",
        },
    )
    # 実行
    result = apply_operation(_set_content(), operation, schema=_SET_SCHEMA)
    # 検証
    assert result == {
        "models": [
            {"name": "Row", "meta": {"x": 1, "y": 2}},
            {"name": "Col", "label": "l"},
        ],
        "notes": {"main": "a", "a.b": "v"},
    }


def test_apply_operation_when_set_ref_path_element() -> None:
    """`#` で始まる `set` のキーで要素そのものへマージする（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        set={"#models[Col]": {"kind": "k"}},
    )
    # 実行
    result = apply_operation(_set_content(), operation, schema=_SET_SCHEMA)
    # 検証
    assert result["models"] == [
        {"name": "Row", "meta": {"x": 1}},
        {"name": "Col", "kind": "k"},
    ]


@pytest.mark.parametrize(
    ("key", "message"),
    [
        pytest.param("#models[Zzz].label", "name が Zzz の要素がありません", id="missing_element"),
        pytest.param("#models[Col].other.label", "にキー other がありません", id="missing_middle"),
        pytest.param(
            "models[Col].label",
            "`#` で始めて x-key の値で要素を指してください",
            id="selector",
        ),
    ],
)
def test_apply_operation_when_set_ref_path_unresolved(key: str, message: str) -> None:
    """`set` のキーを解けない（異常系）。"""
    # 準備
    current = _set_content()
    operation = UpdateOp(op="update", id="doc-1", expected_version="v1", set={key: "n"})
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(current, operation, schema=_SET_SCHEMA)
    assert [violation.path for violation in exc_info.value.violations] == [f"set.{key}"]
    assert message in exc_info.value.violations[0].rule
    assert current == _set_content()


def test_apply_operation_when_add_to_selector_path() -> None:
    """`#` で始まらず要素の選び方を含むキー（異常系）。"""
    # 準備
    current = _models_content()
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        add_to={"models[Row].properties": ["d"]},
        remove_from={"models[Row].properties": ["a"]},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(current, operation, schema=_MODELS_SCHEMA)
    assert [violation.path for violation in exc_info.value.violations] == [
        "add_to.models[Row].properties",
        "remove_from.models[Row].properties",
    ]
    assert current == _models_content()


def test_apply_operation_when_add_to_ref_path_unresolved() -> None:
    """参照の型の項目のパスを解けない・配列でない（異常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        add_to={"#models[Zzz].properties": ["d"]},
        remove_from={"#models[Row].name": ["d"]},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(_models_content(), operation, schema=_MODELS_SCHEMA)
    assert [violation.path for violation in exc_info.value.violations] == [
        "add_to.#models[Zzz].properties",
        "remove_from.#models[Row].name",
    ]


def test_apply_operation_when_add_to_index_path() -> None:
    """位置で指すキーは今までどおり（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        add_to={"functions[0].refs": ["x"]},
    )
    # 実行
    result = apply_operation({"functions": [{"name": "f"}]}, operation)
    # 検証
    assert result == {"functions": [{"name": "f", "refs": ["x"]}]}


def test_apply_operation_when_unset_ref_path() -> None:
    """参照の型の項目のパスで要素の中の項目を削除する（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        unset=["#models[Col].properties"],
    )
    # 実行
    result = apply_operation(_models_content(), operation, schema=_MODELS_SCHEMA)
    # 検証
    assert result == {
        "models": [
            {"name": "Row", "properties": ["a"]},
            {"name": "Col"},
        ]
    }


def test_apply_operation_when_unset_unresolved() -> None:
    """`unset` の要素を解けない（異常系）。"""
    # 準備
    current = _models_content()
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        unset=["models[Row].properties", "#models[Zzz].properties"],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(current, operation, schema=_MODELS_SCHEMA)
    assert [violation.path for violation in exc_info.value.violations] == [
        "unset.models[Row].properties",
        "unset.#models[Zzz].properties",
    ]
    assert current == _models_content()


_FLOWS_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {
        "flows": {
            "type": "array",
            "x-key": "name",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "summary": {"type": "string"}},
            },
        },
        "notes": {"type": "array", "items": {"type": "string"}},
    },
}


def _flows_content() -> YamlObject:
    """`x-key` の配列 `flows` を持つ内容を返す。"""
    return {
        "flows": [
            {"name": "A", "summary": "s1"},
            {"name": "B", "summary": "s2"},
            {"name": "C", "summary": "s3"},
        ]
    }


def test_apply_operation_when_remove_from_x_key() -> None:
    """x-key の値と要素のオブジェクトで削除する（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        remove_from={"flows": ["B", {"name": "C", "summary": "s3"}, "B"]},
    )
    # 実行
    result = apply_operation(_flows_content(), operation, schema=_FLOWS_SCHEMA)
    # 検証
    assert result == {"flows": [{"name": "A", "summary": "s1"}]}


def test_apply_operation_when_remove_from_x_key_missing() -> None:
    """x-key を持つ配列に削除する要素が無い値（異常系）。"""
    # 準備
    current = _flows_content()
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        remove_from={"flows": ["A", "Z", {"name": "A", "summary": "x"}]},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_operation(current, operation, schema=_FLOWS_SCHEMA)
    violations = exc_info.value.violations
    assert [violation.path for violation in violations] == [
        "remove_from.flows",
        "remove_from.flows",
    ]
    assert "Z" in violations[0].rule
    assert "summary" in violations[1].rule
    assert "x" in violations[1].rule
    assert current == _flows_content()


def test_apply_operation_when_remove_from_without_x_key() -> None:
    """x-key を持たない配列は今までどおり（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        remove_from={"notes": ["b", "z"]},
    )
    # 実行
    result = apply_operation({"notes": ["a", "b"]}, operation, schema=_FLOWS_SCHEMA)
    # 検証
    assert result == {"notes": ["a"]}


def test_apply_operation_when_remove_then_add() -> None:
    """1 つの操作で削除してから追加する（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="doc-1",
        expected_version="v1",
        remove_from={"flows": ["A"], "notes": ["a"]},
        add_to={"flows": [{"name": "A", "summary": "s9"}], "notes": ["a"]},
    )
    # 実行
    result = apply_operation({**_flows_content(), "notes": ["a"]}, operation, schema=_FLOWS_SCHEMA)
    # 検証
    assert result == {
        "flows": [
            {"name": "B", "summary": "s2"},
            {"name": "C", "summary": "s3"},
            {"name": "A", "summary": "s9"},
        ],
        "notes": ["a"],
    }


def test_apply_operation_when_skipped() -> None:
    """何もしなかった unset・remove_from を集める（正常系）。"""
    from project_index.features.write.types import (
        SkippedOperation,
    )

    # 準備
    current: YamlObject = {"notes": {"mcp/server.py の補足": "x"}, "labels": ["a"]}
    operation = UpdateOp(
        op="update",
        id="d1",
        expected_version="v1",
        unset=["notes.mcp/server.py の補足", "notes.nonexistent"],
        remove_from={"labels": ["a", "z"], "missing": ["x"]},
    )
    skipped: list[SkippedOperation] = []
    # 実行
    result = apply_operation(current, operation, skipped=skipped)
    # 検証
    assert result == {"notes": {"mcp/server.py の補足": "x"}, "labels": []}
    assert skipped == [
        SkippedOperation(path="unset.notes.mcp/server.py の補足", reason="項目がありません"),
        SkippedOperation(path="unset.notes.nonexistent", reason="項目がありません"),
        SkippedOperation(path="remove_from.labels", reason="z の要素がありません"),
        SkippedOperation(path="remove_from.missing", reason="項目がありません"),
    ]
