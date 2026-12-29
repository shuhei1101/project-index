"""公開関数の呼び出しの書き換えの前に、対象のリポジトリを読み取りで確認する。"""

import sys

sys.dont_write_bytecode = True

from common import positional_calls, target_root  # noqa: E402


def main(argv: list[str]) -> int:
    """対象のリポジトリを確認する。"""
    # 対象のリポジトリ
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("対象のリポジトリ: failed")
        print(error)
        return 1
    print(f"対象のリポジトリ: ok（{root}）")
    # 追跡しているファイルを読み取れるか
    try:
        _ = positional_calls(root)
    except RuntimeError as error:
        print("ファイルの読み取り: failed")
        print(error)
        return 1
    print("ファイルの読み取り: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
