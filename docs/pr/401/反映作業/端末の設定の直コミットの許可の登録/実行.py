"""配信元 project-index の行に、書き込みの API から直コミットできる種類として rule_index を追加する。

登録済みの種類は変えず、1 行の変更（PATCH）で `write_api_kinds` を送信して、その行の配信元を再読み込みさせる。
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
    # 配信元の設定が rule_index を許可していない: マージした変更が develop のワークツリーへ入っていない
    if common.KIND not in (common.allowed_kinds() or []):
        return common.fail(
            "前提確認", f"{common.CONFIG} の direct_commit.kinds に {common.KIND} がありません"
        )
    try:
        version, row = common.fetch()
    except RuntimeError as error:
        return common.fail("前提確認", str(error))
    print("前提確認: ok")

    # 計画: 送信する write_api_kinds
    step = "直コミットできる種類の登録"
    current = common.write_api_kinds(row)
    planned = common.with_kind(current)
    if planned == current:
        print(f"{step}: skipped")
        return 0
    print(f"{common.TARGET} の write_api_kinds: {current} → {planned}")
    if argv:
        print(f"{step}: changed")
        return 0

    # 適用: 1 行の変更で write_api_kinds を送信し、その行の配信元を再読み込みさせる
    try:
        common.apply_kinds(version, row, common.with_kind)
    except RuntimeError as error:
        return common.fail(step, str(error))
    print(f"{step}: changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
