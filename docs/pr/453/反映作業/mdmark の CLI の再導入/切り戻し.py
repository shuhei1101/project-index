"""端末の mdmark の CLI を、この作業 PR の前の既定の参照（v0.17.1）で再導入する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cli  # noqa: E402
import shared  # noqa: E402

try:
    current = cli.version()
    # 実行の後の状態でない: ほかの作業が入れたバージョンを上書きしない
    if current not in (shared.EXPECTED_VERSION, cli.PREVIOUS_VERSION):
        print("前提確認: failed")
        print(f"mdmark の CLI が {current} で、この作業が入れた {shared.EXPECTED_VERSION} ではない")
        sys.exit(1)
    print("前提確認: ok")
    if current == cli.PREVIOUS_VERSION:
        print("mdmark の CLI の書き戻し: skipped")
        sys.exit(0)
    cli.install(cli.PREVIOUS_VERSION)
    current = cli.version()
except Exception as error:  # noqa: BLE001
    print("mdmark の CLI の書き戻し: failed")
    print(error)
    sys.exit(1)
ok = current == cli.PREVIOUS_VERSION
print(f"mdmark の CLI の書き戻し: {'changed' if ok else 'failed'}（{current}）")
sys.exit(0 if ok else 1)
