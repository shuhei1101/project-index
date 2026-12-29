from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest

from project_index.features.post_write.notified import NotifiedStore
from project_index.features.post_write.service import build_response, build_tasks, judge_tasks
from project_index.features.post_write.types import NOTICE_PROMPT_ID, JudgeFailedError, Notice
from project_index.features.prompt_doc.runtime import DEFAULT_PROMPTS_DIR, load_prompts
from project_index.features.seen.types import SessionKey
from project_index.features.sources.types import DocumentTable
from tests.unit.project_index.features.post_write.conftest import (
    FILES_TABLE,
    RULES_TABLE,
    SOURCE_FILES,
    files_table,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.post_write.types import JudgeTask
    from project_index.features.prompt_doc.runtime import PromptSet
    from project_index.features.sources.types import ServedSource, SourceConfig


@pytest.fixture
def prompts() -> PromptSet:
    """同梱した通知の文面のプロンプトを読んだ一式を返す。"""
    return load_prompts(DEFAULT_PROMPTS_DIR, required=[NOTICE_PROMPT_ID])


@pytest.fixture
def make_notice() -> Callable[[str], Notice]:
    """`update_row` の判定を作る関数を返す。"""

    def _make(path: str) -> Notice:
        return Notice(path=path, source="sample", action="update_row", files_yaml="docs/files.yml")

    return _make


def test_build_tasks(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """含む配信元ごとの依頼を作り、含まれないパスを除外する（正常系）。"""
    # 準備
    write_files(tmp_path / "a", SOURCE_FILES)
    write_files(tmp_path / "b", SOURCE_FILES)
    disabled = DocumentTable(id="off", paths=["off/*"], schema_path="s.yaml", enabled=False)
    config = make_source_config(documents=[FILES_TABLE, disabled])
    sources = [
        make_served_source(id="a", root=tmp_path / "a", config=config),
        make_served_source(id="b", root=tmp_path / "b", config=config),
    ]
    paths = [
        str(tmp_path / "a/docs/a.md"),
        str(tmp_path / "a/docs/b.md"),
        str(tmp_path / "b/docs/a.md"),
        str(tmp_path / "a/docs/a.md"),
        str(tmp_path / "outside.md"),
    ]
    # 実行
    tasks = build_tasks(paths, sources)
    # 検証
    assert [task.source for task in tasks] == ["a", "a", "b"]
    assert [task.relative for task in tasks] == ["docs/a.md", "docs/b.md", "docs/a.md"]
    assert tasks[0].path == str(tmp_path / "a/docs/a.md")
    assert tasks[0].base == tmp_path / "a"
    assert tasks[0].documents == [FILES_TABLE]
    assert tasks[0].config_paths == ["project-index.yaml"]
    assert tasks[0].is_git is False


def test_build_tasks_when_worktree(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """ワークツリーのファイル（正常系）。"""
    # 準備
    source = make_served_source(
        root=tmp_path,
        config=make_source_config(documents=[FILES_TABLE]),
        is_git=True,
        repo_root=tmp_path,
        worktree_globs=[f"{tmp_path}/.claude/worktrees/*"],
    )
    # 実行
    tasks = build_tasks([str(tmp_path / ".claude/worktrees/x/docs/a.md")], [source])
    # 検証
    assert len(tasks) == 1
    assert tasks[0].base == tmp_path / ".claude/worktrees/x"
    assert tasks[0].relative == "docs/a.md"
    assert tasks[0].is_git is True


def test_build_tasks_when_worktree_of_subfolder(
    git_repo: Callable[..., Path],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """リポジトリの下のフォルダが配信元のワークツリー（正常系）。"""
    # 準備
    repo = git_repo({"docs/project-index.yaml": "name: sample\n"})
    source = make_served_source(
        root=repo / "docs",
        config=make_source_config(documents=[files_table("guide/files.yml")]),
        is_git=True,
        repo_root=repo,
        worktree_globs=[f"{repo}/.claude/worktrees/*"],
    )
    # 実行
    tasks = build_tasks([str(repo / ".claude/worktrees/x/docs/guide/a.md")], [source])
    # 検証
    assert len(tasks) == 1
    assert tasks[0].base == repo / ".claude/worktrees/x/docs"
    assert tasks[0].relative == "guide/a.md"


def test_judge_tasks(
    tmp_path: Path, make_task: Callable[..., JudgeTask], make_notice: Callable[[str], Notice]
) -> None:
    """対象に該当した判定のみを依頼の順に返却する（正常系）。"""
    # 準備
    tasks = [make_task(tmp_path, name) for name in ("a.md", "b.md", "c.md")]
    first, _, third = (task.path for task in tasks)
    answers = {first: make_notice(first), third: make_notice(third)}

    async def judge(task: JudgeTask) -> Notice | None:
        return answers.get(task.path)

    # 実行
    outcome = asyncio.run(judge_tasks(tasks, judge=judge))
    # 検証
    assert [notice.path for notice in outcome.notices] == [first, third]
    assert outcome.failed is False


def test_judge_tasks_when_failed(
    tmp_path: Path,
    make_task: Callable[..., JudgeTask],
    make_notice: Callable[[str], Notice],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """失敗したパスを除いて、残りを判定する（異常系）。"""
    # 準備
    tasks = [make_task(tmp_path, name) for name in ("a.md", "b.md")]
    first, second = (task.path for task in tasks)
    answers = iter([JudgeFailedError("終了した"), make_notice(second)])

    async def judge(task: JudgeTask) -> Notice | None:
        answer = next(answers)
        if isinstance(answer, JudgeFailedError):
            raise answer
        return answer

    # 実行
    outcome = asyncio.run(judge_tasks(tasks, judge=judge))
    # 検証
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert [notice.path for notice in outcome.notices] == [second]
    assert outcome.failed is True
    assert len(errors) == 1
    assert first in errors[0]


def test_build_response(
    source_root: Path,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_notice: Callable[[str], Notice],
    prompts: PromptSet,
) -> None:
    """同じファイルの通知を 1 回のみ返却する（正常系）。"""
    # 準備
    config = make_source_config(documents=[FILES_TABLE, RULES_TABLE])
    source = make_served_source(root=source_root, config=config)
    notified = NotifiedStore()
    key = SessionKey("s1", "")
    judged = [make_notice(str(source_root / "docs/a.md"))]
    # 実行
    first = build_response(key, judged, sources=[source], notified=notified, prompts=prompts)
    second = build_response(key, judged, sources=[source], notified=notified, prompts=prompts)
    # 検証
    assert first.notices == judged
    assert first.additional_context != ""
    assert second.notices == []
    assert second.additional_context == ""


def test_build_response_when_aliases_and_rule_index(
    source_root: Path,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_notice: Callable[[str], Notice],
    prompts: PromptSet,
) -> None:
    """エイリアスとルールの索引の行を追加する（正常系）。"""
    # 準備
    terms = DocumentTable(
        id="terms",
        paths=["docs/glossary/*.yaml"],
        schema_path="schemas/glossary.schema.yaml",
        records="terms",
        alias_type="term",
    )
    (source_root / "rules.yaml").write_text("rules: []\n", encoding="utf-8")
    config = make_source_config(documents=[FILES_TABLE, RULES_TABLE, terms])
    source = make_served_source(root=source_root, config=config)
    judged = [make_notice(str(source_root / "docs/a.md"))]
    # 実行
    result = build_response(
        SessionKey("s1", ""), judged, sources=[source], notified=NotifiedStore(), prompts=prompts
    )
    # 検証
    assert "エイリアス" in result.additional_context
    assert "rules.yaml" in result.additional_context
