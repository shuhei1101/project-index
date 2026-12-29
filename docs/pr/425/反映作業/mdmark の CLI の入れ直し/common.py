"""端末の mdmark の CLI のバージョンと、稼働中の索引のサーバーの commit を確認する共通の処理。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# 端末の設定の `mdmark_ref` の既定値
EXPECTED_VERSION = "v0.16.0"
# この作業 PR で新規作成するファイル。稼働中の commit にあれば、マージした既定値を含む
NEW_FILE = "mdmark-version.ini"
# `git ls-tree`・`mdmark --version` の上限。実測の最大 0.49 秒の 10 倍（5 回計測）を切り上げる
CHECK_TIMEOUT_SEC = 5


def _run(argv: list[str]) -> str:
    """読み取りのコマンドを 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=shared.within(CHECK_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode != 0:
        msg = f"{' '.join(argv)}: 終了コード {result.returncode}\n{result.stderr[-500:]}"
        raise RuntimeError(msg)
    return result.stdout.strip()


def cli_version() -> str:
    """`PATH` で使用される mdmark の CLI の `--version` の出力を返却する。"""
    path = shutil.which("mdmark")
    if path is None:
        msg = "PATH に mdmark がありません"
        raise RuntimeError(msg)
    return _run([path, "--version"])


def running_commit() -> str:
    """稼働中の索引のサーバーが起動した commit を返却する。"""
    return shared.status()["commit"]


def includes_change(commit: str) -> bool:
    """この作業 PR の変更を含む commit か（無い commit は例外になる）。"""
    return bool(_run(["git", "-C", CLONE, "ls-tree", "--name-only", commit, "--", NEW_FILE]))
