"""PATH の mdmark の --version の出力の全体が、既定の参照のタグと一致することを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

try:
    version = common.cli_version()
except Exception as error:  # noqa: BLE001
    print("mdmark の CLI のバージョン: failed")
    print(error)
    sys.exit(1)
ok = version == common.EXPECTED_VERSION
print(f"mdmark の CLI のバージョン: {'ok' if ok else 'failed'}（{version}）")
sys.exit(0 if ok else 1)
