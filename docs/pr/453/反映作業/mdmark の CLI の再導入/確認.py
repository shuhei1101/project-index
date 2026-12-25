"""PATH の mdmark の --version の出力の全体が、既定の参照のタグと一致することを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cli  # noqa: E402
import shared  # noqa: E402

try:
    current = cli.version()
except Exception as error:  # noqa: BLE001
    print("mdmark の CLI のバージョン: failed")
    print(error)
    sys.exit(1)
ok = current == shared.EXPECTED_VERSION
print(f"mdmark の CLI のバージョン: {'ok' if ok else 'failed'}（{current}）")
sys.exit(0 if ok else 1)
