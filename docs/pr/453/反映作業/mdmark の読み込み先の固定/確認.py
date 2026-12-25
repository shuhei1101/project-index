"""配布先のリポジトリの書き換えの対象の mdmark の参照が全て追従するバージョンを指し、mdmark-version.ini がそのタグかを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import COMPLIANCE_FILE, pinned, remaining, target_root, target_version  # noqa: E402


def main(argv: list[str]) -> int:
    """準拠バージョン・残りの参照・手作業で判断する参照を観測する。"""
    try:
        root, _ = target_root(argv)
    except ValueError as error:
        print("対象のリポジトリ: failed")
        print(error)
        return 1
    try:
        version = target_version(allow_latest=False)
    except RuntimeError as error:
        print("対象のバージョン: failed")
        print(error)
        return 1
    print(f"対象のバージョン: ok（v{version}）")
    failed = False
    # 準拠バージョンのファイル
    ini = root / COMPLIANCE_FILE
    first = ini.read_text(encoding="utf-8").splitlines()[0] if ini.exists() else None
    print(f"{COMPLIANCE_FILE}: {first}")
    if first == f"v{version}":
        print("準拠バージョン: ok")
    else:
        print("準拠バージョン: failed")
        failed = True
    # ほかのバージョンを指す参照
    try:
        rest = remaining(root, version)
    except RuntimeError as error:
        print("mdmark の参照: failed")
        print(error)
        return 1
    for line in rest:
        print(line)
    if rest:
        print(f"mdmark の参照: failed（{len(rest)} 行）")
        failed = True
    else:
        print("mdmark の参照: ok")
    # 書き換えの対象外の参照。残すかを手作業で判断するため、失敗にはしない
    try:
        kept = pinned(root, version)
    except RuntimeError as error:
        print("手作業で判断する参照（commit の ID・integrity）: failed")
        print(error)
        return 1
    for line in kept:
        print(line)
    print(f"手作業で判断する参照（commit の ID・integrity）: ok（{len(kept)} 件）")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
