"""mdmark の読み込み先の固定の前に、対象のリポジトリ・mdmark のタグ・npm の registry を読み取りで確認する。"""

import sys

sys.dont_write_bytecode = True

from common import REGISTRY, latest_version, published, target_root  # noqa: E402


def main(argv: list[str]) -> int:
    """対象のリポジトリ・mdmark のタグ・npm の公開を確認する。"""
    # 対象のリポジトリ
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("対象のリポジトリ: failed")
        print(error)
        return 1
    print(f"対象のリポジトリ: ok（{root}）")
    # mdmark のバージョンのタグ
    try:
        version = latest_version()
    except RuntimeError as error:
        print("mdmark のタグ: failed")
        print(error)
        return 1
    print(f"mdmark のタグ: ok（v{version}）")
    # そのバージョンが npm で公開されているか
    try:
        is_published = published(version)
    except RuntimeError as error:
        print("npm の公開: failed")
        print(error)
        return 1
    if not is_published:
        print("npm の公開: failed")
        print(f"{REGISTRY}/{version} が見つかりません")
        return 1
    print("npm の公開: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
