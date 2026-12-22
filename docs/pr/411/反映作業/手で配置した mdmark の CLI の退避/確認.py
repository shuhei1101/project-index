"""PATH で使用される mdmark の CLI が、npm の配置先の CLI であることを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

try:
    installed = common.installed_cli()
    used = common.used_cli()
    used_version = common.version(used) if used else None
    installed_version = common.version(installed)
except Exception as error:  # noqa: BLE001
    print("使用される CLI: failed")
    print(error)
    sys.exit(1)
print(f"PATH の mdmark: {used}（{used_version}）")
print(f"npm の配置先の mdmark: {installed}（{installed_version}）")
same = used is not None and used.resolve() == installed.resolve()
if not same or used_version != installed_version:
    print("使用される CLI: failed")
    sys.exit(1)
print("使用される CLI: ok")
