from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.access.types import Target, script_at

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.sources.types import ServedSource


def test_target_config_base(make_served_source: Callable[..., ServedSource]) -> None:
    """ワークツリーの中の設定ファイルのフォルダ（正常系）。"""
    # 準備
    source = make_served_source(
        root=Path("/r"), config_dir=PurePosixPath("content/node-docs/brain")
    )
    target = Target(source, Path("/wt"), None, Path("/wt"), "write")
    # 実行
    result = target.config_base
    # 検証
    assert result == Path("/wt/content/node-docs/brain")


@pytest.mark.parametrize(
    ("worktree", "expected"),
    [
        pytest.param(None, (Path("/r"), "abc"), id="clone"),
        pytest.param(Path("/w"), None, id="worktree"),
    ],
)
def test_script_at(
    make_served_source: Callable[..., ServedSource],
    worktree: Path | None,
    expected: tuple[Path, str] | None,
) -> None:
    """クローン本体と設定の commit（正常系）。"""
    # 準備
    source = make_served_source(root=Path("/r"), main_root=Path("/r"), config_commit="abc")
    target = Target(source, Path("/r"), None, worktree, "write")
    # 実行
    result = script_at(target)
    # 検証
    assert result == expected
