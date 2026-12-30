"""実行スクリプトがルール索引へ加えた条件と適用先のみを取り除く。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from _common import REVERT_SUBJECT, StepError, check_worktree, publish, report, restored  # noqa: E402  `__pycache__` を作らない設定の後に import する

STEP = "ルール索引の書き戻し"


def main() -> int:
    """加えた条件と適用先を取り除いてプッシュし、終了コードを返却する。"""
    try:
        check_worktree()
        print("前提確認: ok")
        publish(STEP, restored, REVERT_SUBJECT, switched_index=False)
    except StepError as error:
        return report(error)
    return 0


if __name__ == "__main__":
    sys.exit(main())
