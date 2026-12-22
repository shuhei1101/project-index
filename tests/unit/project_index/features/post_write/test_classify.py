from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from project_index.features.post_write.classify import classify_path
from project_index.features.sources.types import DocumentTable
from tests.unit.project_index.features.post_write.conftest import files_table

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.post_write.types import JudgeTask


def test_classify_path_when_row(source_root: Path, make_task: Callable[..., JudgeTask]) -> None:
    """行のあるファイル（正常系）。"""
    # 準備
    task = make_task(source_root, "docs/a.md")
    # 実行
    result = classify_path(task)
    # 検証
    assert result is not None
    assert result.path == str(source_root / "docs/a.md")
    assert result.source == "sample"
    assert result.action == "update_row"
    assert result.files_yaml == "docs/files.yml"


def test_classify_path_when_no_row(source_root: Path, make_task: Callable[..., JudgeTask]) -> None:
    """行の無いファイル（正常系）。"""
    # 準備
    task = make_task(source_root, "docs/b.md")
    # 実行
    result = classify_path(task)
    # 検証
    assert result is not None
    assert result.action == "add_row"
    assert result.files_yaml == "docs/files.yml"


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("docs/files.yml", id="files_yaml"),
        pytest.param("project-index.yaml", id="source_config"),
        pytest.param("docs/rule/doc-1.yaml", id="yaml_document"),
        pytest.param("tmp/x.md", id="out_of_range"),
        pytest.param("docs/node_modules/x.md", id="skipped_folder"),
        pytest.param("docs/missing/x.md", id="missing_folder"),
    ],
)
def test_classify_path_when_not_target(
    source_root: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
    relative: str,
) -> None:
    """対象外のパス（正常系）。"""
    # 準備
    write_files(source_root, {"docs/node_modules/x.md": "# x\n"})
    # 実行
    result = classify_path(make_task(source_root, relative))
    # 検証
    assert result is None


def test_classify_path_when_nested_index(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
) -> None:
    """深いフォルダの管理用の YAML を選ぶ（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "files.yml": "files: []\n",
            "docs/guide/files.yml": "files: []\n",
            "docs/guide/a.md": "# a\n",
        },
    )
    tables = [
        files_table("files.yml", table_id="root"),
        files_table("docs/guide/files.yml", table_id="guide"),
    ]
    # 実行
    result = classify_path(make_task(tmp_path, "docs/guide/a.md", documents=tables))
    # 検証
    assert result is not None
    assert result.files_yaml == "docs/guide/files.yml"


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("docs/x.yaml", id="other_table"),
        pytest.param("docs/out.log", id="git_ignored"),
    ],
)
def test_classify_path_when_other_table_or_ignored(
    git_repo: Callable[..., Path], make_task: Callable[..., JudgeTask], relative: str
) -> None:
    """ほかの行の文書と Git が無視するファイルは対象外（正常系）。"""
    # 準備
    root = git_repo(
        {".gitignore": "*.log\n", "files.yml": "files: []\n", "docs/x.yaml": "id: x\nname: x\n"}
    )
    (root / "docs/out.log").write_text("log\n", encoding="utf-8")
    yaml_docs = DocumentTable(
        id="docs", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    task = make_task(root, relative, documents=[files_table("files.yml"), yaml_docs], is_git=True)
    # 実行
    result = classify_path(task)
    # 検証
    assert result is None


def test_classify_path_when_tracked_but_ignored(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_task: Callable[..., JudgeTask],
) -> None:
    """Git が管理するファイルは、無視のパターンに該当しても除外しない（正常系）。"""
    # 準備
    root = git_repo({".gitignore": "*.log\n", "files.yml": "files: []\n", "docs/x.md": "# x\n"})
    (root / "docs/a.log").write_text("log\n", encoding="utf-8")
    run_git(root, "add", "--force", "docs/a.log")
    task = make_task(root, "docs/a.log", documents=[files_table("files.yml")], is_git=True)
    # 実行
    result = classify_path(task)
    # 検証
    assert result is not None


def test_classify_path_when_symlinked_folder(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
) -> None:
    """シンボリックリンクのフォルダの下は対象外（正常系）。"""
    # 準備
    write_files(tmp_path, {"files.yml": "files: []\n", "docs/a.md": "# a\n"})
    (tmp_path / "link").symlink_to(tmp_path / "docs", target_is_directory=True)
    task = make_task(tmp_path, "link/a.md", documents=[files_table("files.yml")])
    # 実行
    result = classify_path(task)
    # 検証
    assert result is None


def test_classify_path_when_other_folder_exists(
    source_root: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """書き込んだパスの親以外のフォルダを読み込まない（正常系）。"""
    # 準備
    write_files(source_root, {"other/c.md": "# c\n"})
    opened: list[str] = []
    real_scandir = os.scandir

    def recording_scandir(path: str | os.PathLike[str]) -> object:
        opened.append(os.path.relpath(path, source_root))
        return real_scandir(path)

    def failing_walk(*args: object, **kwargs: object) -> None:
        pytest.fail("os.walk を呼んだ")

    monkeypatch.setattr(os, "scandir", recording_scandir)
    monkeypatch.setattr(os, "walk", failing_walk)
    # 実行
    result = classify_path(make_task(source_root, "docs/a.md"))
    # 検証
    assert result is not None
    # 配信元の外部（YAML のライブラリが自身のフォルダを開く）は対象にしない
    assert sorted(path for path in opened if not path.startswith("..")) == [".", "docs"]
