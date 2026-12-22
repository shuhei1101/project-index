"""クローンとリモートの commit を読む共通の処理。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# git の 1 回の上限。最も重い ls-remote の実測の最大 1.83 秒の 10 倍（3 回計測）を切り上げる
GIT_TIMEOUT_SEC = 20
# この作業 PR で追加する ID。稼働中の commit のファイルにあれば、マージした変更を含む
CHANGED_FILE = "content/prompts/hooks/post-write-notice.yaml"
NEW_TEXT = "flowchart-metadata-draft"


def _git(*args: str) -> str:
    """クローンで git を 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        ["git", "-C", CLONE, *args],
        capture_output=True,
        text=True,
        timeout=shared.within(GIT_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode != 0:
        msg = f"git -C {CLONE} {' '.join(args)}: {result.stderr.strip()}"
        raise shared.TransientError(msg)
    return result.stdout.strip()


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return _git("rev-parse", "HEAD")


def remote_head() -> str:
    """リモートの develop の commit を 1 回取得する。"""
    return _git("ls-remote", "origin", "refs/heads/develop").split()[0]


def includes_change(commit: str) -> bool:
    """この作業 PR の変更を含む commit か（無い commit は例外になる）。"""
    return NEW_TEXT in _git("show", f"{commit}:{CHANGED_FILE}")
