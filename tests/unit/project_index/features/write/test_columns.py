from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.sources.types import DocumentTable
from project_index.features.write import columns as columns_module
from project_index.features.write.operations import (
    CreateOp,
    TextEdit,
    UpdateOp,
)
from project_index.shared.errors import InvalidArgumentError

if TYPE_CHECKING:
    from collections.abc import Callable


def _decisions_table(**overrides: object) -> DocumentTable:
    """共通のキーと列名の対応を持つ文書の行を返す。"""
    values: dict[str, object] = {
        "id": "decisions",
        "paths": ["decisions/*.yaml"],
        "schema_path": "schemas/decision.schema.yaml",
        "metadata": {"name": "title", "description": "meta.summary"},
    }
    values.update(overrides)
    return cast("Callable[..., DocumentTable]", DocumentTable)(**values)


def test_to_columns() -> None:
    """update の項目のパスを読み替える（正常系）。"""
    # 準備
    operation = UpdateOp(
        op="update",
        id="d1",
        expected_version="v1",
        set={"name": "A", "tags": ["x"]},
        unset=["description"],
        text_edits=[TextEdit(field="name", old="a", new="b")],
    )
    # 実行
    result = columns_module.to_columns(operation, _decisions_table(), index=0)
    # 検証
    assert result.set == {"title": "A", "tags": ["x"]}
    assert result.unset == ["meta.summary"]
    assert result.text_edits[0].field == "title"
    assert operation.set == {"name": "A", "tags": ["x"]}


def test_to_columns_when_data() -> None:
    """create の data を列へ入れる（正常系）。"""
    # 準備
    operation = CreateOp(
        op="create",
        kind="decisions",
        data={"name": "A", "description": "d", "tags": ["x"]},
    )
    # 実行
    result = columns_module.to_columns(operation, _decisions_table(), index=0)
    # 検証
    assert result.data == {"title": "A", "meta": {"summary": "d"}, "tags": ["x"]}


@pytest.mark.parametrize(
    ("metadata", "values"),
    [
        pytest.param(
            {"name": "title", "description": "meta.summary"}, {"title": "A"}, id="column-name"
        ),
        pytest.param({}, {"name": "A"}, id="no-mapping"),
    ],
)
def test_to_columns_when_column_name(metadata: dict[str, str], values: dict[str, str]) -> None:
    """列名をそのまま渡す（正常系）。"""
    # 準備
    operation = UpdateOp(op="update", id="d1", expected_version="v1", set={**values})
    # 実行
    result = columns_module.to_columns(operation, _decisions_table(metadata=metadata), index=0)
    # 検証
    assert result.set == values


def test_to_columns_when_both() -> None:
    """共通のキーと列名を両方渡す（異常系）。"""
    # 準備
    operation = UpdateOp(
        op="update", id="d1", expected_version="v1", set={"name": "a", "title": "b"}
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        columns_module.to_columns(operation, _decisions_table(), index=2)
    assert exc_info.value.violations[0].path == "operations[2].set.name"
    assert "title" in exc_info.value.violations[0].rule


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


def test_to_given_keys() -> None:
    """列名の項目のパスを指定したキーへ戻す（正常系）。"""
    from project_index.features.write.columns import to_given_keys

    from project_index.features.write.types import (
        SkippedOperation,
    )

    # 準備
    given = UpdateOp(op="update", id="d1", expected_version="v1", unset=["name", "other"])
    table = _decisions_table(metadata={"name": "title"})
    skipped = [
        SkippedOperation(path="unset.title", reason="項目がありません"),
        SkippedOperation(path="unset.other", reason="項目がありません"),
    ]
    # 実行
    result = to_given_keys(skipped, given, table)
    # 検証
    assert [item.path for item in result] == ["unset.name", "unset.other"]


def test_to_given_keys_when_array_column() -> None:
    """書き戻しが足した配列の列名を共通のキーへ戻す（正常系）。"""
    from project_index.features.write.columns import to_given_keys

    from project_index.features.write.types import (
        SkippedOperation,
    )

    # 準備
    given = UpdateOp(op="update", id="d1", expected_version="v1", unset=["labels"])
    table = _decisions_table(metadata={"labels": "items[].name"})
    skipped = [SkippedOperation(path="unset.items", reason="項目がありません")]
    # 実行
    result = to_given_keys(skipped, given, table)
    # 検証
    assert [item.path for item in result] == ["unset.labels"]


def test_to_given_keys_when_selected_key() -> None:
    """選んだ要素のキーへは戻さない（正常系）。"""
    from project_index.features.write.columns import to_given_keys

    from project_index.features.write.types import (
        SkippedOperation,
    )

    # 準備
    given = UpdateOp(op="update", id="r1", expected_version="v1", unset=["main_tags", "tags"])
    skipped = [SkippedOperation(path="unset.tags", reason="項目がありません")]
    # 実行
    result = to_given_keys(skipped, given, _tags_table())
    # 検証
    assert [item.path for item in result] == ["unset.tags"]
