from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.access.types import WORKTREE_DESCRIPTION, Target, script_at
from project_index.features.changes.types import ChangesRequest
from project_index.features.describe.types import DescribeRequest
from project_index.features.related.types import RelatedRequest
from project_index.features.search.types import MatchWordsRequest, SearchRequest
from project_index.features.write.types import DeleteRequest, WriteToolRequest

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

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


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(DescribeRequest, id="describe"),
        pytest.param(SearchRequest, id="search_docs"),
        pytest.param(RelatedRequest, id="trace_related"),
        pytest.param(ChangesRequest, id="list_changes"),
        pytest.param(MatchWordsRequest, id="list_match_words"),
        pytest.param(WriteToolRequest, id="write_docs"),
        pytest.param(DeleteRequest, id="delete_docs"),
    ],
)
def test_worktree_description(model: type[BaseModel]) -> None:
    """文書の MCP の全てのツールの worktree に、絶対パスで指定する説明が付く（正常系）。"""
    # 実行
    description = model.model_fields["worktree"].description
    # 検証
    assert description == WORKTREE_DESCRIPTION
