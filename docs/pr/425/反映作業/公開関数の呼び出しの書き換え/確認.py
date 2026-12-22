"""配布先のリポジトリに、mdmark の公開関数を位置引数で呼んでいる箇所が残っていないかを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import positional_calls, target_root  # noqa: E402


def main(argv: list[str]) -> int:
    """位置引数の呼び出しの残りを観測する。"""
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("対象のリポジトリ: failed")
        print(error)
        return 1
    try:
        calls = positional_calls(root)
    except RuntimeError as error:
        print("位置引数の呼び出し: failed")
        print(error)
        return 1
    for call in calls:
        print(call)
    if calls:
        print(f"位置引数の呼び出し: failed（{len(calls)} 行）")
        return 1
    print("位置引数の呼び出し: ok（0 行）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
