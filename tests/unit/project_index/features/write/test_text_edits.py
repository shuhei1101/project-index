from __future__ import annotations

import pytest
from project_index.features.write.text_edits import apply_body

from project_index.features.write.operations import (
    CreateOp,
    Operation,
    TextEdit,
    UpdateOp,
)
from project_index.shared.errors import InvalidArgumentError


@pytest.mark.parametrize(
    ("current_body", "operation", "expected"),
    [
        pytest.param(
            None,
            CreateOp(
                op="create", kind="notes", data={"id": "n2", "path": "n2.md", "@body": "本文"}
            ),
            "本文",
            id="create",
        ),
        pytest.param(
            "a\nb",
            UpdateOp(op="update", id="n1", expected_version="v1", set={"@body": "x"}),
            "x",
            id="set",
        ),
        pytest.param(
            "a\nb",
            UpdateOp(
                op="update",
                id="n1",
                expected_version="v1",
                text_edits=[TextEdit(field="@body", old="b", new="c")],
            ),
            "a\nc",
            id="text_edits",
        ),
        pytest.param(
            "a\nb",
            UpdateOp(op="update", id="n1", expected_version="v1", set={"name": "y"}),
            None,
            id="no_body",
        ),
    ],
)
def test_apply_body(current_body: str | None, operation: Operation, expected: str | None) -> None:
    """create・set・text_edits の本文（正常系）。"""
    # 準備
    index = 0
    # 実行
    result = apply_body(current_body, operation, index=index)
    # 検証
    assert result == expected


def test_apply_body_when_text_edit_ambiguous() -> None:
    """本文の old が 2 か所に一致する（異常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="n1",
        expected_version="v1",
        text_edits=[TextEdit(field="@body", old="a", new="b")],
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_body("a a", operation, index=1)
    assert exc_info.value.violations[0].path == "operations[1].text_edits[0].old"


@pytest.mark.parametrize(
    ("operation", "expected_path"),
    [
        pytest.param(
            UpdateOp(op="update", id="n1", expected_version="v1", set={"@body": None}),
            "operations[0].set.@body",
            id="update_null",
        ),
        pytest.param(
            CreateOp(op="create", kind="notes", data={"id": "n2", "path": "n2.md", "@body": 123}),
            "operations[0].data.@body",
            id="create_number",
        ),
    ],
)
def test_apply_body_when_not_string(operation: Operation, expected_path: str) -> None:
    """文字列でない @body（異常系）。"""
    # 準備
    index = 0
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        apply_body("a", operation, index=index)
    assert [v.path for v in exc_info.value.violations] == [expected_path]
