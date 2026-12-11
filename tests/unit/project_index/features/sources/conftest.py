from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.sources.types import (
        ServedSource,
    )

BRAIN_CONFIG = (
    "name: brain\n"
    "paths_base: ../../..\n"
    "documents:\n"
    "  - id: knowhow\n"
    "    paths: [docs/knowhow/*.yaml, content/node-docs/shared/*.yaml]\n"
    "    schema: note.schema.yaml\n"
)
NOTE_SCHEMA = "title: note\ntype: object\n"


@pytest.fixture
def cloned_source(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """git リポジトリのクローン本体の配信元を返す。"""
    root = git_repo(sample_files)
    return make_served_source(
        id="sample",
        root=root,
        config_files=[root / "project-index.yaml"],
        is_git=True,
        repo_root=root,
    )


@pytest.fixture
def worktree(cloned_source: ServedSource, run_git: Callable[..., str], tmp_path: Path) -> Path:
    """クローン本体のワークツリーを作って返す。"""
    path = tmp_path / "wt"
    run_git(cloned_source.root, "worktree", "add", "-b", "feat/x", str(path))
    return path


@pytest.fixture
def brain_files() -> dict[str, str]:
    """ノードのフォルダに設定ファイルを置き、上のフォルダの文書を配信するリポジトリのファイルを返す。"""
    return {
        "content/node-docs/brain/project-index.yaml": BRAIN_CONFIG,
        "content/node-docs/brain/note.schema.yaml": NOTE_SCHEMA,
        "content/node-docs/brain/sub/.keep": "",
        "docs/knowhow/a.yaml": "id: a\n",
        "content/node-docs/shared/b.yaml": "id: b\n",
    }
