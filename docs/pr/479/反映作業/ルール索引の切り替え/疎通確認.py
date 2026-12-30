"""knowledge の worktree と origin に、読み取りのみでつながるかを確認する。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from _common import BRANCH, StepError, check_worktree, report, run_git_network  # noqa: E402  `__pycache__` を作らない設定の後に import する


def main() -> int:
    """対象ごとに結果の行を出力し、終了コードを返却する。"""
    try:
        check_worktree()
        print("knowledge の worktree: ok")
        run_git_network("knowledge の origin", "ls-remote", "origin", f"refs/heads/{BRANCH}")
        print("knowledge の origin: ok")
        ref = "refs/reflection/rule-index-project-index-access"
        run_git_network("プッシュの権限", "fetch", "origin", f"+refs/heads/{BRANCH}:{ref}")
        run_git_network(
            "プッシュの権限", "push", "--dry-run", "origin", f"{ref}:refs/heads/{BRANCH}"
        )
        print("プッシュの権限: ok")
    except StepError as error:
        return report(error)
    return 0


if __name__ == "__main__":
    sys.exit(main())
