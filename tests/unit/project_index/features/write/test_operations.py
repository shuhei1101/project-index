import pytest
from pydantic import TypeAdapter, ValidationError

from project_index.features.search.types import Condition
from project_index.features.write.operations import (
    OPERATIONS_MAX,
    CreateOp,
    Operation,
    OperationInput,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    UpdateOp,
    check_operations,
)
from project_index.shared.errors import InvalidArgumentError


def test_check_operations() -> None:
    """全ての `op` の必須のキーがそろう（正常系）。"""
    # 準備
    operations: list[Operation] = [
        CreateOp(op="create", kind="rules", data={"id": "a"}),
        UpdateOp(op="update", id="a", expected_version="v1"),
        ReplaceOp(op="replace", id="a", expected_version="v1", data={"id": "a"}),
        RenameOp(op="rename", id="a", expected_version="v1", new_id="b"),
        ReplaceTextOp(
            op="replace_text",
            filter=Condition(field="id", op="eq", values=["a"]),
            old="x",
            new="y",
        ),
    ]
    # 実行
    result = check_operations(operations)
    # 検証
    assert result is None


def test_check_operations_when_missing() -> None:
    """必須のキーが無い（異常系）。"""
    # 準備
    operations: list[Operation] = [
        CreateOp(op="create", data={"id": "a"}),
        RenameOp(op="rename", id="a", expected_version="v1"),
        ReplaceTextOp(
            op="replace_text",
            filter=Condition(field="id", op="eq", values=["a"]),
            old="",
            new="y",
        ),
    ]
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        check_operations(operations)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].kind",
        "operations[1].new_id",
        "operations[2].old",
    ]


def test_check_operations_when_too_many() -> None:
    """件数の上限を超える（異常系）。"""
    # 準備
    operations: list[Operation] = [UpdateOp(op="update", id="a", expected_version="v1")] * (
        OPERATIONS_MAX + 1
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        check_operations(operations)
    assert [violation.path for violation in exc_info.value.violations] == ["operations"]


def test_check_operations_when_maximum() -> None:
    """呼び出し元の件数の上限で判定する（正常系）。"""
    # 準備
    operations: list[Operation] = [UpdateOp(op="update", id="a", expected_version="v1")] * (
        OPERATIONS_MAX + 1
    )
    # 実行・検証
    check_operations(operations, maximum=OPERATIONS_MAX + 1)


def test_operation_when_key_not_allowed() -> None:
    """`op` が持てないキー（異常系）。"""
    # 準備
    adapter: TypeAdapter[Operation] = TypeAdapter(Operation)
    value = {"op": "create", "kind": "rules", "data": {"id": "a"}, "set": {"name": "x"}}
    # 実行・検証
    with pytest.raises(ValidationError, match="set"):
        adapter.validate_python(value)


def test_check_operations_when_replace_content() -> None:
    """`content` だけを持つ `replace`（正常系）。"""
    # 準備
    operations: list[Operation] = [
        ReplaceOp(op="replace", id="a", expected_version="v1", content="id: a\nname: A\n"),
    ]
    # 実行
    result = check_operations(operations)
    # 検証
    assert result is None


def test_check_operations_when_replace_data_and_content() -> None:
    """`replace` の `data`・`content` が両方ある・両方無い（異常系）。"""
    # 準備
    operations: list[Operation] = [
        ReplaceOp(
            op="replace",
            id="a",
            expected_version="v1",
            data={"id": "a"},
            content="id: a\n",
        ),
        ReplaceOp(op="replace", id="a", expected_version="v1"),
    ]
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        check_operations(operations)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].content",
        "operations[1].data",
    ]


def test_operation_when_content_not_replace() -> None:
    """`replace` でない操作の `content`（異常系）。"""
    # 準備
    adapter: TypeAdapter[Operation] = TypeAdapter(Operation)
    value = {"op": "update", "id": "a", "expected_version": "v1", "content": "id: a\n"}
    # 実行・検証
    with pytest.raises(ValidationError, match="content"):
        adapter.validate_python(value)


def test_check_operations_when_input() -> None:
    """ファイルを受ける操作でも、必須のキーと `data`・`content` の併用を確認する（異常系）。"""
    # 準備
    operations = TypeAdapter(list[OperationInput]).validate_python(
        [
            {"op": "update", "id": "a", "text_edits": []},
            {"op": "replace", "id": "b", "expected_version": "v1", "content": {"@file": "x"}},
            {
                "op": "replace",
                "id": "c",
                "expected_version": "v1",
                "data": {"id": "c"},
                "content": {"@file": "x"},
            },
        ]
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        check_operations(operations)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].expected_version",
        "operations[2].content",
    ]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"@file": ""}, id="empty"),
        pytest.param({"@file": 3}, id="not_string"),
        pytest.param({"@file": "x", "other": 1}, id="extra_key"),
        pytest.param({"path": "x"}, id="field_name"),
    ],
)
def test_operation_input_when_text_file_malformed(value: dict[str, object]) -> None:
    """`content` と `text_edits[].new` は、形式の誤ったファイルの指定を受けない（異常系）。"""
    # 準備
    adapter = TypeAdapter[OperationInput](OperationInput)
    # 実行・検証
    with pytest.raises(ValidationError):
        adapter.validate_python({"op": "replace", "content": value})
    with pytest.raises(ValidationError):
        adapter.validate_python(
            {"op": "update", "text_edits": [{"field": "f", "old": "o", "new": value}]}
        )


def test_operation_when_text_file() -> None:
    """書き込みの API と共用する操作は、ファイルの指定を受けない（異常系）。"""
    # 準備
    adapter = TypeAdapter[Operation](Operation)
    # 実行・検証
    with pytest.raises(ValidationError, match="content"):
        adapter.validate_python({"op": "replace", "content": {"@file": "x"}})
