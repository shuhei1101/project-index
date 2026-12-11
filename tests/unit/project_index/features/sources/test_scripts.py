from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import pytest

from project_index.features.sources.scripts import run_script_at, script_stamp
from project_index.shared.child_process import ScriptFailedError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_run_script_at(git_repo: Callable[..., Path], run_git: Callable[..., str]) -> None:
    """commit のスクリプトを動かす（正常系）。"""
    # 準備
    repo = git_repo({"scripts/a.py": 'print("develop")\n'})
    commit = run_git(repo, "rev-parse", "HEAD").strip()
    (repo / "scripts/a.py").write_text('print("disk")\n', encoding="utf-8")
    # 実行
    result = run_script_at(
        [sys.executable, "scripts/a.py"], cwd=repo, timeout_sec=10, at=(repo, commit)
    )
    # 検証
    assert result.stdout == "develop\n"


def test_run_script_at_when_none(git_repo: Callable[..., Path]) -> None:
    """`at` が無ければ作業ツリーのスクリプトを動かす（正常系）。"""
    # 準備
    repo = git_repo({"scripts/a.py": 'print("develop")\n'})
    (repo / "scripts/a.py").write_text('print("disk")\n', encoding="utf-8")
    # 実行
    result = run_script_at([sys.executable, "scripts/a.py"], cwd=repo, timeout_sec=10, at=None)
    # 検証
    assert result.stdout == "disk\n"


def test_run_script_at_when_failed(
    git_repo: Callable[..., Path], run_git: Callable[..., str]
) -> None:
    """失敗の例外は元のコマンドを持つ（異常系）。"""
    # 準備
    repo = git_repo({"scripts/fail.py": "import sys\nsys.exit(1)\n"})
    commit = run_git(repo, "rev-parse", "HEAD").strip()
    # 実行・検証
    with pytest.raises(ScriptFailedError) as exc_info:
        run_script_at(
            [sys.executable, "scripts/fail.py"], cwd=repo, timeout_sec=10, at=(repo, commit)
        )
    assert exc_info.value.run == [sys.executable, "scripts/fail.py"]


def test_script_stamp_when_script_changed(tmp_path: Path) -> None:
    """スクリプトのファイルを書き換えると状態が変わる（正常系）。"""
    # 準備
    script = tmp_path / "scripts" / "a.py"
    script.parent.mkdir()
    script.write_text('print("a")\n', encoding="utf-8")
    os.utime(script, ns=(1_000_000_000, 1_000_000_000))
    before = script_stamp(tmp_path, ["python3", "scripts/a.py"], use_git=False)
    script.write_text('print("bb")\n', encoding="utf-8")
    os.utime(script, ns=(2_000_000_000, 2_000_000_000))
    # 実行
    after = script_stamp(tmp_path, ["python3", "scripts/a.py"], use_git=False)
    # 検証
    assert before != ""
    assert after != ""
    assert before != after


def test_script_stamp_when_command_only(tmp_path: Path) -> None:
    """作業ツリーのファイルを指さない `run` は空の文字列（正常系）。"""
    # 実行
    result = script_stamp(tmp_path, ["project-index", "prompt-doc"], use_git=False)
    # 検証
    assert result == ""
