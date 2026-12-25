"""配布先のリポジトリの mdmark の参照を追従するバージョンへ書き換え、mdmark-version.ini を作る。"""

import sys

sys.dont_write_bytecode = True

from common import (  # noqa: E402
    MAX_CHANGED_FILES,
    PACKAGE,
    ensure_not_older,
    plan,
    published,
    target_root,
    target_version,
    unified_diff,
)


def main(argv: list[str]) -> int:
    """前提確認・計画・適用の順に読み込み先を固定する。"""
    # 前提確認: 対象のリポジトリ・追従するバージョン（配布先の準拠バージョンより前でないこと）・npm の公開
    try:
        root, dry_run = target_root(argv)
        version = target_version(allow_latest=dry_run)
        ensure_not_older(root, version)
        is_published = published(version)
    except (ValueError, RuntimeError) as error:
        print("前提確認: failed")
        print(error)
        return 1
    if not is_published:
        print("前提確認: failed")
        print(f"npm の registry に {PACKAGE} {version} がありません（{version} の公開を待つ）")
        return 1
    print(f"前提確認: ok（{root}）")
    print(f"対象のバージョン: ok（v{version}）")

    # 計画: 書き換えるファイルと差分
    try:
        changes = plan(root, version)
    except RuntimeError as error:
        print("計画: failed")
        print(error)
        return 1
    if not changes:
        print("読み込み先の固定: skipped")
        return 0
    if len(changes) > MAX_CHANGED_FILES:
        print("前提確認: failed")
        print(f"書き換えるファイルが {len(changes)} 件で上限 {MAX_CHANGED_FILES} 件を超えます")
        return 1
    for path, (before, after) in changes.items():
        print(unified_diff(root, path, before, after), end="")
    if dry_run:
        print(f"読み込み先の固定: changed（{len(changes)} ファイル）")
        return 0

    # 適用: 書き込む（変更は Git の作業ツリーの変更のため、退避はしない）
    for path, (_, after) in changes.items():
        _ = path.write_text(after, encoding="utf-8")
    print(f"読み込み先の固定: changed（{len(changes)} ファイル）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
