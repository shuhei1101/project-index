"""配布先のリポジトリで、mdmark の公開関数を位置引数で呼んでいる箇所を一覧にする。

呼び出しはリポジトリごとに記載方法が異なるため、このスクリプトは書き換えず、
一覧に沿って実行者がオブジェクト 1 つの引数（`mount({ el, ...opts })` など）へ書き換える。
"""

import sys

sys.dont_write_bytecode = True

from common import FUNCTIONS, positional_calls, target_root  # noqa: E402


def main(argv: list[str]) -> int:
    """前提確認・計画の順に位置引数の呼び出しを一覧にする。"""
    # 前提確認: 対象のリポジトリ
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("前提確認: failed")
        print(error)
        return 1
    print(f"前提確認: ok（{root}）")
    print(f"対象の公開関数: {', '.join(FUNCTIONS)}")

    # 計画: 位置引数の呼び出しの一覧（--dry-run も同じ）
    try:
        calls = positional_calls(root)
    except RuntimeError as error:
        print("位置引数の呼び出し: failed")
        print(error)
        return 1
    for call in calls:
        print(call)
    # 呼び出しが無ければ書き換えるものは無い
    if not calls:
        print("位置引数の呼び出し: skipped")
        return 0
    print(
        f"位置引数の呼び出し: missing（{len(calls)} 行。一覧の行をオブジェクト 1 つの引数へ書き換える）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
