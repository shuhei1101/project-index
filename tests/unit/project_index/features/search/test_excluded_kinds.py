from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.search.excluded_kinds import excluded_kind_notes
from project_index.features.search.types import Condition
from project_index.features.settings.types import ExcludedRow

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.types import ServedSource

SPECS_ROW = ExcludedRow(
    index=1,
    kind="specs",
    errors=("documents[1].schema: スキーマを YAML として読み込めない",),
)


@pytest.fixture
def excluded_source(make_served_source: Callable[..., ServedSource]) -> ServedSource:
    """`specs` の行を除外した配信元 sample。"""
    return make_served_source(id="sample", excluded_rows=(SPECS_ROW,))


def test_excluded_kind_notes(excluded_source: ServedSource) -> None:
    """除外した種類を指す（正常系）。"""
    # 準備
    condition = Condition(field="kind", op="eq", values=["rules", "specs"])
    # 実行
    result = excluded_kind_notes(excluded_source, condition)
    # 検証
    assert result == [
        "sample: 種類 specs は配信から除外しています"
        "（documents[1].schema: スキーマを YAML として読み込めない）"
    ]


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(Condition(field="kind", op="eq", values=["rules"]), id="not_excluded"),
        pytest.param(None, id="no_filter"),
    ],
)
def test_excluded_kind_notes_when_not_excluded(
    excluded_source: ServedSource, condition: Condition | None
) -> None:
    """除外した種類を指さない（正常系）。"""
    # 実行
    result = excluded_kind_notes(excluded_source, condition)
    # 検証
    assert result == []
