from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.post_write.types import JudgeTask
from project_index.features.sources.types import DocumentTable

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

# 行のある a.md・行の無い b.md・範囲の外部の tmp/x.md を持つ配信元のファイル
SOURCE_FILES = {
    "project-index.yaml": "name: sample\n",
    "docs/files.yml": "files:\n  - path: a.md\n",
    "docs/a.md": "# a\n",
    "docs/b.md": "# b\n",
    "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
    "tmp/x.md": "# x\n",
}
# YAML の文書の行
RULES_TABLE = DocumentTable(
    id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
)


def files_table(*paths: str, table_id: str = "files") -> DocumentTable:
    """管理用の YAML の行を作る。"""
    return DocumentTable(
        id=table_id,
        paths=list(paths),
        schema_path="schemas/files.schema.yaml",
        records="files",
        body_file="path",
    )


# 範囲の Markdown の管理用の YAML の行（docs/files.yml が docs/ の配下を受け持つ）
FILES_TABLE = files_table("docs/files.yml")


@pytest.fixture
def make_task() -> Callable[..., JudgeTask]:
    """配信元のフォルダと相対パスから、判定の依頼を作る関数を返す。"""

    def _make(
        base: Path,
        relative: str,
        *,
        documents: Sequence[DocumentTable] = (FILES_TABLE, RULES_TABLE),
        is_git: bool = False,
    ) -> JudgeTask:
        return JudgeTask(
            path=str(base / relative),
            source="sample",
            base=base,
            relative=relative,
            documents=list(documents),
            config_paths=["project-index.yaml"],
            is_git=is_git,
        )

    return _make


@pytest.fixture
def source_root(tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]) -> Path:
    """`SOURCE_FILES` を持つ、Git でない配信元のフォルダを返す。"""
    root = tmp_path / "sample"
    write_files(root, SOURCE_FILES)
    return root
