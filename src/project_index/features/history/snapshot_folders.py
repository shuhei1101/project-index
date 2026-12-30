"""リビジョンの書き出しのフォルダの分類・大きさ・更新日時と、1 回の削除の集計。"""

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import threading

# 書き出しの途中のフォルダの名前の末尾
TEMP_SUFFIX = ".tmp"
# 削除の途中のフォルダの名前の末尾（`TEMP_SUFFIX` で終わり、commit の書き出しとして扱われない）
DELETED_SUFFIX = f".deleted{TEMP_SUFFIX}"

# repo のフォルダ → （commit のフォルダの並び, 書き出しの途中のフォルダの並び）
type Repos = dict[Path, tuple[list[Path], list[Path]]]

__all__ = [
    "DELETED_SUFFIX",
    "TEMP_SUFFIX",
    "PruneTally",
    "Repos",
    "collect_repos",
    "folder_bytes",
    "mtime_of",
    "remove_empty_repos",
]


@dataclass(slots=True, kw_only=True)
class PruneTally:
    """1 回の削除の、判定を始めた時点の使用番号と、削除したフォルダの数・解放したバイト数。"""

    numbers: dict[Path, int | None]
    deleted: int = 0
    freed: int = 0


def collect_repos(dir: Path) -> Repos:
    """repo のフォルダごとに、commit のフォルダと書き出しの途中のフォルダを集めて返却する。"""
    repos: Repos = {}
    for repo_dir in dir.iterdir():
        if not repo_dir.is_dir():
            continue
        commits: list[Path] = []
        temps: list[Path] = []
        for item in repo_dir.iterdir():
            if not item.is_dir():
                continue
            (temps if item.name.endswith(TEMP_SUFFIX) else commits).append(item)
        repos[repo_dir] = (commits, temps)
    return repos


def folder_bytes(folder: Path) -> int:
    """フォルダの中のファイルの大きさの合計を返却する。"""
    total = 0
    for current, _, names in os.walk(folder):
        for name in names:
            # たどる間に消えたファイルは数えない
            try:
                total += os.lstat(os.path.join(current, name)).st_size
            except OSError:
                continue
    return total


def mtime_of(path: Path) -> float:
    """パスの更新日時を返却する（取れなければ今の時刻にして削除しない）。"""
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time()


def remove_empty_repos(repos: Repos, guard: threading.Lock) -> int:
    """書き出しの無くなった repo のフォルダを、`guard` を保持して削除し、削除した数を返却する。"""
    removed = 0
    for repo_dir, (commits, temps) in list(repos.items()):
        if commits or temps:
            continue
        # 中に書き出し以外の物が残っていれば削除しない
        try:
            with guard:
                repo_dir.rmdir()
        except OSError:
            continue
        del repos[repo_dir]
        removed += 1
    return removed
