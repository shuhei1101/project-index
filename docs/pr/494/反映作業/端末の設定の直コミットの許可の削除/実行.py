"""配信元 project-index の行の write_api_kinds から、配信元の設定に無い種類 module・docs_folder を削除する。

ほかの種類は変えず、1 行の変更（PATCH）で `write_api_kinds` を送信して、その行の配信元を再読み込みさせる。
"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main(argv: list[str]) -> int:
    """前提確認 → 計画 → 適用の順に進める。"""
    # 前提確認: 引数は無しか --dry-run だけ
    if argv not in ([], ["--dry-run"]):
        return common.fail("前提確認", f"受け付けない引数です: {argv}")
    if not common.CONFIG.is_file():
        return common.fail("前提確認", f"{common.CONFIG} がありません")
    # 配信元の設定に種類が残っている: マージした変更が develop のワークツリーへ入っていない
    allowed = common.allowed_kinds()
    if allowed is None:
        return common.fail("前提確認", f"{common.CONFIG} に direct_commit がありません")
    remaining = [kind for kind in common.KINDS if kind in allowed]
    if remaining:
        return common.fail(
            "前提確認", f"{common.CONFIG} の direct_commit.kinds に {remaining} が残っています"
        )
    try:
        version, row = common.fetch()
    except RuntimeError as error:
        return common.fail("前提確認", str(error))
    print("前提確認: ok")

    # 計画: 送信する write_api_kinds
    step = "配信元の設定に無い種類の削除"
    current = common.write_api_kinds(row)
    planned = common.without_kinds(current)
    if planned == current:
        print(f"{step}: skipped")
        return 0
    print(f"{common.TARGET} の write_api_kinds: {current} → {planned}")
    if argv:
        print(f"{step}: changed")
        return 0

    # 適用: 1 行の変更で write_api_kinds を送信し、その行の配信元を再読み込みさせる
    try:
        common.apply_kinds(version, row, common.without_kinds)
    except RuntimeError as error:
        return common.fail(step, str(error))
    print(f"{step}: changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
