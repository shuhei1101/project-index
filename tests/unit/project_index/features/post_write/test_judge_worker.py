from __future__ import annotations

import io
from typing import TYPE_CHECKING

from project_index.features.post_write.judge_worker import serve_tasks

from project_index.features.post_write.types import JudgeReply
from tests.unit.project_index.features.post_write.conftest import RULES_TABLE, SOURCE_FILES

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.post_write.types import JudgeTask


def _serve(*tasks: JudgeTask) -> list[JudgeReply]:
    """依頼を 1 行ずつ入力し、出力の行ごとの結果を返す。"""
    source = io.BytesIO(b"".join(task.model_dump_json().encode() + b"\n" for task in tasks))
    output = io.BytesIO()
    serve_tasks(source, output)
    return [JudgeReply.model_validate_json(line) for line in output.getvalue().splitlines()]


def test_serve_tasks(source_root: Path, make_task: Callable[..., JudgeTask]) -> None:
    """依頼の順に結果を 1 行ずつ返却する（正常系）。"""
    # 準備
    tasks = [make_task(source_root, "docs/a.md"), make_task(source_root, "tmp/x.md")]
    # 実行
    replies = _serve(*tasks)
    # 検証
    assert len(replies) == 2
    assert replies[0].notice is not None
    assert replies[0].notice.action == "update_row"
    assert replies[1] == JudgeReply(notice=None, error=None)


def test_serve_tasks_when_config_changed(
    source_root: Path, make_task: Callable[..., JudgeTask]
) -> None:
    """依頼ごとの設定で判定する（正常系）。"""
    # 準備
    tasks = [
        make_task(source_root, "docs/a.md"),
        make_task(source_root, "docs/a.md", documents=[RULES_TABLE]),
    ]
    # 実行
    replies = _serve(*tasks)
    # 検証
    assert replies[0].notice is not None
    assert replies[1] == JudgeReply(notice=None, error=None)


def test_serve_tasks_when_failed(
    source_root: Path,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_task: Callable[..., JudgeTask],
) -> None:
    """判定の例外を結果で返却し、次の依頼を続ける（異常系）。"""
    # 準備
    broken = tmp_path / "broken"
    write_files(broken, {**SOURCE_FILES, "docs/files.yml": "files: [\n"})
    tasks = [make_task(broken, "docs/a.md"), make_task(source_root, "docs/a.md")]
    # 実行
    replies = _serve(*tasks)
    # 検証
    assert replies[0].notice is None
    assert "YamlLoadError" in (replies[0].error or "")
    assert replies[1].notice is not None
