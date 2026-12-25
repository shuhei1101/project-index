"""mdmark の読み込み先の固定の前に、対象のリポジトリ・追従するバージョン・mdmark のタグ・npm の registry を読み取りで確認する。"""

import sys

sys.dont_write_bytecode = True

from common import (  # noqa: E402
    MDMARK_REPO,
    REGISTRY,
    published,
    tag_exists,
    target_root,
    target_version,
)


def main(argv: list[str]) -> int:
    """対象のリポジトリ・追従するバージョン・mdmark のタグ・npm の公開を確認する。"""
    # 対象のリポジトリ
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("対象のリポジトリ: failed")
        print(error)
        return 1
    print(f"対象のリポジトリ: ok（{root}）")
    # 追従するバージョン
    try:
        version = target_version(allow_latest=False)
    except RuntimeError as error:
        print("対象のバージョン: failed")
        print(error)
        return 1
    print(f"対象のバージョン: ok（v{version}）")
    # そのバージョンのタグが mdmark のリポジトリにあるか（書き換え後の参照に、タグを指す URL を含む）
    try:
        has_tag = tag_exists(version)
    except RuntimeError as error:
        print("mdmark のタグ: failed")
        print(error)
        return 1
    if not has_tag:
        print("mdmark のタグ: failed")
        print(f"{MDMARK_REPO} にタグ v{version} がありません")
        return 1
    print("mdmark のタグ: ok")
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
