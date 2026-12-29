"""退避した手で配置した mdmark の CLI を、元の場所へ戻す。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

plans = []
for path in common.TARGETS:
    # 名前の日時の順で、最後に退避したもの
    backups = sorted(path.parent.glob(f"{path.name}.bak-*"))
    if path.exists():
        print(f"{path}: skipped")
        continue
    if not backups:
        print(f"{path}: failed")
        print(f"{path}.bak-* がありません")
        sys.exit(1)
    plans.append((backups[-1], path))
for backup, path in plans:
    backup.rename(path)
    print(f"{path}: changed")
