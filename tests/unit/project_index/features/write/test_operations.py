from __future__ import annotations

import pytest
from project_index.features.write.operations import (
    OPERATIONS_MAX,
    CreateOp,
    Operation,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    UpdateOp,
    check_operations,
)
from pydantic import TypeAdapter, ValidationError

from project_index.features.search.types import Condition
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


def test_operation_when_key_not_allowed() -> None:
    """`op` が持てないキー（異常系）。"""
    # 準備
    adapter: TypeAdapter[Operation] = TypeAdapter(Operation)
    value = {"op": "create", "kind": "rules", "data": {"id": "a"}, "set": {"name": "x"}}
    # 実行・検証
    with pytest.raises(ValidationError, match="set"):
        adapter.validate_python(value)
