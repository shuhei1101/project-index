"""knowledge のルール索引で、project-index も変更後の設計書のスキーマの案内へ切り替える。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import difflib  # noqa: E402  `__pycache__` を作らない設定の後に import する

from _common import (  # noqa: E402  `__pycache__` を作らない設定の後に import する
    APPLY_SUBJECT,
    INDEX_NAME,
    KNOWLEDGE,
    StepError,
    check_worktree,
    failed_cases,
    publish,
    report,
    switched,
)

STEP = "ルール索引の書き換え"


def main(arguments: list[str]) -> int:
    """前提確認 → 計画 → 適用の順に実行し、終了コードを返却する。"""
    if arguments not in ([], ["--dry-run"]):
        return report(StepError(step="前提確認", reason=f"受け付けない引数: {arguments}"))
    try:
        text = check_worktree()
        updated = switched(text)
        print("前提確認: ok")
        target = str(KNOWLEDGE / INDEX_NAME)
        sys.stdout.writelines(
            difflib.unified_diff(
                text.splitlines(keepends=True), updated.splitlines(keepends=True), target, target
            )
        )
        failures, count = failed_cases(updated, switched_index=True)
        if failures:
            raise StepError(step="切り替えた索引の照合", reason="\n".join(failures))
        print(f"切り替えた索引の照合: ok（{count} 件の操作）")
        if arguments:
            print(f"{STEP}: {'skipped' if updated == text else 'changed'}")
            return 0
        publish(STEP, switched, APPLY_SUBJECT, switched_index=True)
    except StepError as error:
        return report(error)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
