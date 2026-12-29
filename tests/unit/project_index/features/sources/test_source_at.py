from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources import source_at as source_at_module
from project_index.features.sources.schema_ref import RefSchema, SchemaRef
from project_index.features.sources.service import (
    load_source,
)
from project_index.features.sources.source_at import (
    load_source_at,
    prune_source_at,
    source_at_counts,
)
from project_index.shared.errors import ValidationFailedError
from tests.unit.project_index.conftest import git_timeout

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import SourceEntry
    from project_index.features.sources.types import (
        ServedSource,
    )


def test_load_source_at(
    cloned_source: ServedSource,
    worktree: Path,
    sample_files: dict[str, str],
) -> None:
    """ワークツリーの設定（正常系）。"""
    # 準備
    extra = "  - id: notes\n    paths: [docs/note/*.yaml]\n    schema: schemas/rule.schema.yaml\n"
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行
    result = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert [row.id for row in result.config.documents] == ["rules", "notes"]
    assert result.root == worktree
    assert result.id == "sample"


def test_load_source_at_when_config_missing(cloned_source: ServedSource, worktree: Path) -> None:
    """設定のファイルが無い（異常系）。"""
    # 準備
    (worktree / "project-index.yaml").unlink()
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    assert [v.path for v in exc_info.value.violations] == ["config[0]"]


def test_load_source_at_when_ignored_config(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    sample_files: dict[str, str],
    make_served_source: Callable[..., ServedSource],
    tmp_path: Path,
) -> None:
    """無視した先頭の設定はクローン本体のものを使う（正常系）。"""
    # 準備
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    root = git_repo({**files, ".gitignore": "project-index.local.yaml\n"})
    local = root / "project-index.local.yaml"
    local.write_text(sample_files["project-index.yaml"], encoding="utf-8")
    source = make_served_source(
        id="sample", root=root, config_files=[local], is_git=True, repo_root=root
    )
    path = tmp_path / "wt"
    run_git(root, "worktree", "add", "-b", "feat/x", str(path))
    # 実行
    result = load_source_at(source, path, exclusion_check=search_exclude_violations)
    # 検証
    assert result.config_files[0] == local
    assert result.root == path


def test_load_source_at_when_invalid(cloned_source: ServedSource, worktree: Path) -> None:
    """検証に通らない（異常系）。"""
    # 準備
    (worktree / "project-index.yaml").write_text(
        "name: sample\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n",
        encoding="utf-8",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    assert [v.path for v in exc_info.value.violations] == ["documents[0].paths"]


def test_load_source_at_when_unchanged(
    cloned_source: ServedSource, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定が変わっていなければ作り直さない（正常系）。"""
    # 準備
    calls: list[Path | None] = []
    original = source_at_module.assemble_source

    def counting_assemble_source(*args: object, **kwargs: object) -> object:
        calls.append(cast("Path | None", kwargs.get("root_override")))
        return cast("Callable[..., object]", original)(*args, **kwargs)

    monkeypatch.setattr(source_at_module, "assemble_source", counting_assemble_source)
    # 実行
    first = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    second = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert second is first
    assert calls == [worktree]


def test_load_source_at_when_config_changed(
    cloned_source: ServedSource,
    worktree: Path,
    sample_files: dict[str, str],
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_served_source: Callable[..., ServedSource],
    tmp_path: Path,
) -> None:
    """設定が変われば作り直す（正常系）。"""
    # 準備
    extra = "  - id: notes\n    paths: [docs/note/*.yaml]\n    schema: schemas/rule.schema.yaml\n"
    first = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行（ワークツリーの設定を変えた）
    changed = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 実行（元の配信元を再読み込みした別のオブジェクト）
    reloaded_base = make_served_source(
        id="sample",
        root=cloned_source.root,
        config_files=[cloned_source.root / "project-index.yaml"],
        is_git=True,
        repo_root=cloned_source.root,
    )
    rebuilt = load_source_at(reloaded_base, worktree, exclusion_check=search_exclude_violations)
    # 準備（無視した先頭の設定がワークツリーに無い配信元）
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    ignored_root = git_repo({**files, ".gitignore": "project-index.local.yaml\n"}, name="ignored")
    local = ignored_root / "project-index.local.yaml"
    local.write_text(sample_files["project-index.yaml"], encoding="utf-8")
    ignored_source = make_served_source(
        id="ignored",
        root=ignored_root,
        config_files=[local],
        is_git=True,
        repo_root=ignored_root,
    )
    ignored_worktree = tmp_path / "ignored-wt"
    run_git(ignored_root, "worktree", "add", "-b", "feat/y", str(ignored_worktree))
    before_local = load_source_at(
        ignored_source, ignored_worktree, exclusion_check=search_exclude_violations
    )
    (ignored_worktree / "project-index.local.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行（ワークツリーの同じパスに無視した設定を置いた）
    after_local = load_source_at(
        ignored_source, ignored_worktree, exclusion_check=search_exclude_violations
    )
    # 検証
    assert changed is not first
    assert [row.id for row in changed.config.documents] == ["rules", "notes"]
    assert rebuilt is not changed
    assert [row.id for row in rebuilt.config.documents] == ["rules", "notes"]
    assert before_local.config_files[0] == local
    assert after_local is not before_local
    assert after_local.config_files[0] == ignored_worktree / "project-index.local.yaml"
    assert [row.id for row in after_local.config.documents] == ["rules", "notes"]


def test_load_source_at_when_paths_base_set(
    git_repo: Callable[..., Path],
    brain_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    run_git: Callable[..., str],
    tmp_path: Path,
) -> None:
    """ワークツリーでも基準のフォルダを解く（正常系）。"""
    # 準備
    repo = git_repo(brain_files)
    served, _ = load_source(
        make_entry(str(repo / "content/node-docs/brain/project-index.yaml")),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert served is not None
    worktree = tmp_path / "wt"
    run_git(repo, "worktree", "add", "-b", "feat/x", str(worktree))
    # 実行
    result = load_source_at(served, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert result.root == worktree
    assert result.config_dir == PurePosixPath("content/node-docs/brain")


@pytest.fixture
def source_at_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """ほかのテストの作業場所の配信元が残らないよう、空のキャッシュに差し替える。"""
    monkeypatch.setattr(source_at_module, "_SOURCE_AT_CACHE", {})


@pytest.mark.usefixtures("source_at_cache")
def test_prune_source_at(
    cloned_source: ServedSource, worktree: Path, run_git: Callable[..., str], tmp_path: Path
) -> None:
    """無くなったワークツリーの配信元のみを捨てる（正常系）。"""
    # 準備
    other = tmp_path / "other-wt"
    run_git(cloned_source.root, "worktree", "add", "-b", "feat/other", str(other))
    load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    load_source_at(cloned_source, other, exclusion_check=search_exclude_violations)
    before = source_at_counts()
    shutil.rmtree(other)
    # 実行
    prune_source_at()
    # 検証
    assert before == {"sample": 2}
    assert source_at_counts() == {"sample": 1}


@pytest.mark.usefixtures("source_at_cache")
def test_source_at_counts(
    cloned_source: ServedSource, worktree: Path, run_git: Callable[..., str], tmp_path: Path
) -> None:
    """配信元ごとの件数（正常系）。"""
    # 準備
    second = tmp_path / "second-wt"
    run_git(cloned_source.root, "worktree", "add", "-b", "feat/second", str(second))
    other = dataclasses.replace(cloned_source, id="other")
    load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    load_source_at(cloned_source, second, exclusion_check=search_exclude_violations)
    load_source_at(other, worktree, exclusion_check=search_exclude_violations)
    # 実行
    result = source_at_counts()
    # 検証
    assert result == {"sample": 2, "other": 1}


@pytest.mark.usefixtures("source_at_cache")
def test_load_source_at_when_temporary(
    cloned_source: ServedSource,
    worktree: Path,
    sample_files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一時的な失敗で行を除外した結果をキャッシュしない（正常系）。"""
    # 準備
    extra = (
        "  - id: specs\n"
        "    paths: [docs/spec/*.yaml]\n"
        "    schema: {source: shared, path: schemas/spec.schema.yaml, ref: v1}\n"
    )
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    failures = [git_timeout("rev-parse", "v1")]

    def read_schema_ref(_ref: SchemaRef, **_kwargs: object) -> RefSchema:
        if failures:
            raise failures.pop()
        return RefSchema(schema={"title": "spec", "type": "object"}, commit="c1")

    monkeypatch.setattr(
        "project_index.features.sources.config_check.read_schema_ref", read_schema_ref
    )
    # 実行
    first = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    second = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert [row.kind for row in first.excluded_rows] == ["specs"]
    assert first.excluded_rows[0].errors[0].endswith("。次の要求で再度読み込みます")
    assert second.excluded_rows == ()
    assert [row.id for row in second.config.documents] == ["rules", "specs"]
