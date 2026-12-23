from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.settings.types import ExcludedRow, SourceStatus
from project_index.features.sources.registry_status import (
    SourceRows,
    place_row,
    row_at,
    settle_row,
)
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import SourceEntry
    from project_index.features.sources.types import ServedSource

REASON = "sources[0]: 一時的な理由で読み込みに失敗しました"


def _excluded(*kinds: str) -> tuple[ExcludedRow, ...]:
    """除外した行の並びを作る。"""
    return tuple(
        ExcludedRow(index=index, kind=kind, errors=("documents[0].schema: NG",))
        for index, kind in enumerate(kinds)
    )


@pytest.fixture
def make_rows(
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> Callable[..., SourceRows]:
    """ID → 位置の配信中の行を持つ一覧を作る関数を返す。"""

    def _make(**positions: int) -> SourceRows:
        return SourceRows(
            sources={source_id: make_served_source(id=source_id) for source_id in positions},
            entries={
                source_id: (make_entry(f"/tmp/{source_id}/project-index.yaml"), index)
                for source_id, index in positions.items()
            },
            statuses=[make_status(source_id, index) for source_id, index in positions.items()],
        )

    return _make


def test_place_row(
    make_rows: Callable[..., SourceRows],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """同じ位置の行を差し替える（正常系）。"""
    # 準備
    rows = make_rows(a=0, b=1)
    old = rows.sources["b"]
    new = make_served_source(id="b")
    # 実行
    result, dropped = place_row(
        rows, make_entry("/tmp/b/project-index.yaml"), 1, new, make_status("b", 1)
    )
    # 検証
    assert result.sources["b"] is new
    assert [(status.id, status.index) for status in result.statuses] == [("a", 0), ("b", 1)]
    assert dropped is False
    assert rows.sources["b"] is old


def test_place_row_when_not_served(
    make_rows: Callable[..., SourceRows],
    make_entry: Callable[..., SourceEntry],
    make_status: Callable[..., SourceStatus],
) -> None:
    """配信しない結果で配信中の行を除く（正常系）。"""
    # 準備
    rows = make_rows(a=0)
    # 実行
    result, dropped = place_row(
        rows,
        make_entry("/tmp/a/project-index.yaml"),
        0,
        None,
        make_status("a", 0, "not_served"),
    )
    # 検証
    assert result.sources == {}
    assert result.entries == {}
    assert [status.status for status in result.statuses] == ["not_served"]
    assert dropped is False


def test_place_row_when_duplicate_before(
    make_rows: Callable[..., SourceRows],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """先の位置の行と ID が重なる（正常系）。"""
    # 準備
    rows = make_rows(a=0)
    # 実行
    result, dropped = place_row(
        rows,
        make_entry("/tmp/x/project-index.yaml"),
        1,
        make_served_source(id="a"),
        make_status("a", 1),
    )
    # 検証
    assert result.sources["a"] is rows.sources["a"]
    assert result.entries["a"][1] == 0
    assert result.statuses[1].status == "not_served"
    assert [error.path for error in result.statuses[1].errors] == ["sources[1].id"]
    assert dropped is False


def test_place_row_when_duplicate_after(
    make_rows: Callable[..., SourceRows],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """後の位置の行と ID が重なる（正常系）。"""
    # 準備
    rows = make_rows(a=1)
    new = make_served_source(id="a")
    # 実行
    result, dropped = place_row(
        rows, make_entry("/tmp/x/project-index.yaml"), 0, new, make_status("a", 0)
    )
    # 検証
    assert result.sources["a"] is new
    assert result.entries["a"][1] == 0
    assert [status.status for status in result.statuses] == ["serving", "not_served"]
    assert [error.path for error in result.statuses[1].errors] == ["sources[1].id"]
    assert dropped is True


@pytest.mark.parametrize(
    ("served", "status", "excluded"),
    [
        pytest.param(False, "not_served", (), id="not_served"),
        pytest.param(True, "serving", ("specs",), id="row_excluded"),
    ],
)
def test_settle_row(
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
    *,
    served: bool,
    status: str,
    excluded: tuple[str, ...],
) -> None:
    """前の配信元を維持する（正常系）。"""
    # 準備
    previous = make_served_source(id="a")
    loaded = {True: make_served_source(id="a"), False: None}[served]
    new_status = make_status(
        "a", 2, status, excluded_rows=_excluded(*excluded), retry_reason=REASON
    )
    # 実行
    result = settle_row(previous, make_status("a", 1), loaded, new_status)
    # 検証
    assert result[0] is previous
    assert result[1] == make_status("a", 2, retry_reason=REASON)


def test_settle_row_when_fewer_excluded(
    make_served_source: Callable[..., ServedSource], make_status: Callable[..., SourceStatus]
) -> None:
    """除外した行が減る結果を採用する（正常系）。"""
    # 準備
    loaded = make_served_source(id="a")
    status = make_status("a", 0, excluded_rows=_excluded("B"), retry_reason=REASON)
    # 実行
    result = settle_row(
        make_served_source(id="a"),
        make_status("a", 0, excluded_rows=_excluded("A", "B")),
        loaded,
        status,
    )
    # 検証
    assert result[0] is loaded
    assert result[1] is status


def test_settle_row_when_violation(
    make_served_source: Callable[..., ServedSource], make_status: Callable[..., SourceStatus]
) -> None:
    """設定の違反は採用する（正常系）。"""
    # 準備
    status = make_status(
        "a", 0, "not_served", errors=[Violation(path="documents[0].paths", rule="必須")]
    )
    # 実行
    result = settle_row(make_served_source(id="a"), make_status("a", 0), None, status)
    # 検証
    assert result == (None, status)


def test_settle_row_when_no_previous(make_status: Callable[..., SourceStatus]) -> None:
    """前の配信元が無い（正常系）。"""
    # 準備
    status = make_status("a", 0, "not_served", retry_reason=REASON)
    # 実行
    result = settle_row(None, None, None, status)
    # 検証
    assert result == (None, status)


def test_settle_row_when_other_kind_excluded(
    make_served_source: Callable[..., ServedSource], make_status: Callable[..., SourceStatus]
) -> None:
    """件数が減っても、配信中の種類を除外する結果は採用しない（正常系）。"""
    # 準備
    previous = make_served_source(id="a")
    # 実行
    result = settle_row(
        previous,
        make_status("a", 0, excluded_rows=_excluded("A", "B")),
        make_served_source(id="a"),
        make_status("a", 0, excluded_rows=_excluded("C"), retry_reason=REASON),
    )
    # 検証
    assert result[0] is previous
    assert result[1] == make_status("a", 0, excluded_rows=_excluded("A", "B"), retry_reason=REASON)


def test_row_at(make_rows: Callable[..., SourceRows]) -> None:
    """位置の配信中の配信元と状態を返却する（正常系）。"""
    # 準備
    rows = make_rows(a=0, b=1)
    # 実行・検証
    assert row_at(rows, 1) == (rows.sources["b"], rows.statuses[1])
    assert row_at(rows, 2) == (None, None)


def test_row_at_when_duplicate(
    make_rows: Callable[..., SourceRows], make_status: Callable[..., SourceStatus]
) -> None:
    """ID が重なって除外された行に、同じ ID のほかの行の配信元を返却しない（正常系）。"""
    # 準備
    rows = make_rows(a=0)
    dropped = make_status("a", 1, "not_served")
    rows.statuses.append(dropped)
    # 実行・検証
    assert row_at(rows, 1) == (None, dropped)
