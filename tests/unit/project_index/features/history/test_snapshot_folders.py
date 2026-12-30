import os
import threading
import time
from typing import TYPE_CHECKING

from project_index.features.history.snapshot_folders import (
    collect_repos,
    folder_bytes,
    mtime_of,
    remove_empty_repos,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_collect_repos(tmp_path: Path) -> None:
    """commit のフォルダと、末尾が `.tmp` のフォルダを分け、ファイルを除く（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    (repo / "aaa").mkdir(parents=True)
    (repo / "bbb.tmp").mkdir()
    (repo / "ccc.0123.deleted.tmp").mkdir()
    (repo / "memo.txt").write_text("memo", encoding="utf-8")
    (tmp_path / "memo.txt").write_text("memo", encoding="utf-8")
    # 実行
    repos = collect_repos(tmp_path)
    # 検証
    assert list(repos) == [repo]
    assert repos[repo][0] == [repo / "aaa"]
    assert sorted(repos[repo][1]) == [repo / "bbb.tmp", repo / "ccc.0123.deleted.tmp"]


def test_folder_bytes(tmp_path: Path) -> None:
    """入れ子のフォルダのファイルも合計する（正常系）。"""
    # 準備
    (tmp_path / "sub").mkdir()
    (tmp_path / "a").write_bytes(b"xxx")
    (tmp_path / "sub" / "b").write_bytes(b"xx")
    # 実行
    result = folder_bytes(tmp_path)
    # 検証
    assert result == 5


def test_mtime_of(tmp_path: Path) -> None:
    """更新日時を返却する（正常系）。"""
    # 準備
    os.utime(tmp_path, (100, 100))
    # 実行
    result = mtime_of(tmp_path)
    # 検証
    assert result == 100


def test_mtime_of_when_missing(tmp_path: Path) -> None:
    """無いパスは今の時刻にする（正常系）。"""
    # 準備
    before = time.time()
    # 実行
    result = mtime_of(tmp_path / "missing")
    # 検証
    assert before - 1 <= result <= time.time() + 1


def test_remove_empty_repos(tmp_path: Path) -> None:
    """書き出しもほかの物も無い repo のフォルダのみを削除する（正常系）。"""
    # 準備
    empty = tmp_path / "empty"
    used = tmp_path / "used"
    other = tmp_path / "other"
    empty.mkdir()
    (used / "aaa").mkdir(parents=True)
    other.mkdir()
    (other / "memo.txt").write_text("memo", encoding="utf-8")
    repos = collect_repos(tmp_path)
    # 実行
    removed = remove_empty_repos(repos, threading.Lock())
    # 検証
    assert removed == 1
    assert not empty.exists()
    assert sorted(repos) == [other, used]
