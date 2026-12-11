from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.sources.types import DocumentTable
from project_index.features.write.operations import (
    CreateOp,
    Operation,
    TextEdit,
    UpdateOp,
)
from project_index.shared.errors import InvalidArgumentError

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.shared.json_types import YamlObject


def _tags_table(**overrides: object) -> DocumentTable:
    """`tags` を全ての要素のキー、`main_tags` を選んだ要素のキーにした文書の行を返す。"""
    values: dict[str, object] = {
        "id": "rules",
        "paths": ["docs/rule/*.yaml"],
        "schema_path": "schemas/rule.schema.yaml",
        "metadata": {"tags": "tags[].name", "main_tags": "tags[main].name"},
    }
    values.update(overrides)
    return cast("Callable[..., DocumentTable]", DocumentTable)(**values)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(
            {"add_to": {"tags": ["c"]}},
            [{"name": "a", "main": True}, {"name": "b"}, {"name": "c"}],
            id="add-to",
        ),
        pytest.param({"remove_from": {"tags": ["b"]}}, [{"name": "a", "main": True}], id="remove"),
        pytest.param(
            {"set": {"tags": ["a", "c", "d"]}},
            [{"name": "a", "main": True}, {"name": "c"}, {"name": "d"}],
            id="set",
        ),
    ],
)
def test_expand_array_keys(change: YamlObject, expected: list[YamlObject]) -> None:
    """全ての要素のキーの追加・削除・置き換え（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "b"}]}
    operation = cast("Callable[..., UpdateOp]", UpdateOp)(
        op="update", id="r1", expected_version="v1", **change
    )
    # 実行
    result = expand_array_keys(operation, _tags_table(), current, index=0)
    # 検証
    assert result.set["tags"] == expected


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(
            {"set": {"main_tags": ["c"]}},
            [{"name": "a"}, {"name": "c", "main": True}, {"name": "d"}],
            id="set",
        ),
        pytest.param(
            {"add_to": {"main_tags": ["d"]}},
            [{"name": "a", "main": True}, {"name": "c"}, {"name": "d", "main": True}],
            id="add-to",
        ),
        pytest.param(
            {"remove_from": {"main_tags": ["a"]}},
            [{"name": "a"}, {"name": "c"}, {"name": "d"}],
            id="remove",
        ),
        pytest.param(
            {"unset": ["main_tags"]}, [{"name": "a"}, {"name": "c"}, {"name": "d"}], id="unset"
        ),
    ],
)
def test_expand_array_keys_when_main(change: YamlObject, expected: list[YamlObject]) -> None:
    """選んだ要素のキーの操作（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "c"}, {"name": "d"}]}
    operation = cast("Callable[..., UpdateOp]", UpdateOp)(
        op="update", id="r1", expected_version="v1", **change
    )
    # 実行
    result = expand_array_keys(operation, _tags_table(), current, index=0)
    # 検証
    assert result.set["tags"] == expected


def test_expand_array_keys_when_create() -> None:
    """create の data（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    operation = CreateOp(
        op="create",
        kind="rules",
        data={"name": "r2", "tags": ["a", "b"], "main_tags": ["b"]},
    )
    # 実行
    result = expand_array_keys(operation, _tags_table(), None, index=0)
    # 検証
    assert result.data == {"name": "r2", "tags": [{"name": "a"}, {"name": "b", "main": True}]}


def test_expand_array_keys_when_unknown_name() -> None:
    """配列に無い名前（異常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "b"}]}
    operation = UpdateOp(op="update", id="r1", expected_version="v1", set={"main_tags": ["z"]})
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        expand_array_keys(operation, _tags_table(), current, index=1)
    assert exc_info.value.violations[0].path == "operations[1].set.main_tags"
    assert "z" in exc_info.value.violations[0].rule


def test_expand_array_keys_when_plain() -> None:
    """[] を使わない行（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    operation = UpdateOp(op="update", id="r1", expected_version="v1", set={"tags": ["x"]})
    # 実行
    result = expand_array_keys(
        operation, _tags_table(metadata={"name": "title"}), {"tags": []}, index=0
    )
    # 検証
    assert result == operation


@pytest.mark.parametrize(
    ("operation", "expected_path"),
    [
        pytest.param(
            CreateOp(
                op="create",
                kind="rules",
                data={"name": "r2", "tags": [{"name": "a", "main": True}]},
            ),
            "operations[2].data.tags",
            id="create-data",
        ),
        pytest.param(
            UpdateOp(op="update", id="r1", expected_version="v1", add_to={"tags": [{"name": "c"}]}),
            "operations[2].add_to.tags",
            id="add-to",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="r1",
                expected_version="v1",
                remove_from={"main_tags": [{"name": "a"}]},
            ),
            "operations[2].remove_from.main_tags",
            id="remove-from-main",
        ),
    ],
)
def test_expand_array_keys_when_objects(operation: Operation, expected_path: str) -> None:
    """要素が文字列でない配列（異常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject | None = (
        None if operation.op == "create" else {"tags": [{"name": "a", "main": True}, {"name": "b"}]}
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        expand_array_keys(operation, _tags_table(), current, index=2)
    assert exc_info.value.violations[0].path == expected_path
    assert "名前（文字列）の配列" in exc_info.value.violations[0].rule


@pytest.mark.parametrize(
    ("change", "expected_path"),
    [
        pytest.param({"set": {"tags": "a"}}, "operations[0].set.tags", id="tags"),
        pytest.param({"set": {"main_tags": "a"}}, "operations[0].set.main_tags", id="main-tags"),
    ],
)
def test_expand_array_keys_when_string(change: YamlObject, expected_path: str) -> None:
    """配列でなく文字列 1 つ（異常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "b"}]}
    operation = cast("Callable[..., UpdateOp]", UpdateOp)(
        op="update", id="r1", expected_version="v1", **change
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        expand_array_keys(operation, _tags_table(), current, index=0)
    assert exc_info.value.violations[0].path == expected_path


def _nested_table() -> DocumentTable:
    """`related` をどの深さの `refs` もまとめる列名にした文書の行を返す。"""
    return DocumentTable(
        id="nested",
        paths=["nested/*.yaml"],
        schema_path="schemas/nested.schema.yaml",
        metadata={"related": "**.refs[]"},
    )


@pytest.mark.parametrize(
    ("operation", "expected_path"),
    [
        pytest.param(
            UpdateOp(op="update", id="n1", expected_version="v1", set={"related": []}),
            "operations[0].set.related",
            id="set",
        ),
        pytest.param(
            UpdateOp(op="update", id="n1", expected_version="v1", unset=["related"]),
            "operations[0].unset",
            id="unset",
        ),
        pytest.param(
            CreateOp(op="create", kind="nested", data={"id": "n4", "related": []}),
            "operations[0].data.related",
            id="data",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="n1",
                expected_version="v1",
                text_edits=[TextEdit(field="related", old="a", new="b")],
            ),
            "operations[0].text_edits[0].field",
            id="text-edits",
        ),
    ],
)
def test_expand_array_keys_when_any_depth(operation: Operation, expected_path: str) -> None:
    """どの深さの列もまとめるキーへの操作（異常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"id": "n1", "refs": [], "functions": [{"refs": []}]}
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        expand_array_keys(operation, _nested_table(), current, index=0)
    assert exc_info.value.violations[0].path == expected_path
    assert "**.refs[]" in exc_info.value.violations[0].rule


def test_expand_array_keys_when_any_depth_column_name() -> None:
    """どの深さの列もまとめるキーの列名をそのまま渡す（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"id": "n1", "refs": [], "functions": [{"refs": []}]}
    operation = UpdateOp(op="update", id="n1", expected_version="v1", set={"refs": []})
    # 実行
    result = expand_array_keys(operation, _nested_table(), current, index=0)
    # 検証
    assert result == operation


def test_expand_array_keys_when_remove_then_add() -> None:
    """同じ名前を remove_from と add_to に渡す（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}, {"name": "b"}]}
    operation = UpdateOp(
        op="update",
        id="r1",
        expected_version="v1",
        remove_from={"tags": ["b"], "main_tags": ["a"]},
        add_to={"tags": ["b"], "main_tags": ["a"]},
    )
    # 実行
    result = expand_array_keys(operation, _tags_table(), current, index=0)
    # 検証
    assert result.set["tags"] == [{"name": "a", "main": True}, {"name": "b"}]


def test_expand_array_keys_when_remove_from_missing_name() -> None:
    """配列に無い名前の remove_from を集める（正常系）。"""
    from project_index.features.write.array_keys import expand_array_keys

    from project_index.features.write.types import (
        SkippedOperation,
    )

    # 準備
    current: YamlObject = {"tags": [{"name": "a", "main": True}]}
    operation = UpdateOp(
        op="update",
        id="r1",
        expected_version="v1",
        remove_from={"tags": ["z"], "main_tags": ["y"]},
    )
    skipped: list[SkippedOperation] = []
    # 実行
    result = expand_array_keys(operation, _tags_table(), current, index=0, skipped=skipped)
    # 検証
    assert result.set == {"tags": [{"name": "a", "main": True}]}
    assert skipped == [
        SkippedOperation(path="remove_from.tags", reason="z の要素がありません"),
        SkippedOperation(path="remove_from.main_tags", reason="y の要素がありません"),
    ]
