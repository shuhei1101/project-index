"""プラグインの導入の記録と claude の CLI を参照できることを確認する。"""

import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

failed = False
installs = common.installs()
print(f"プラグインの導入先: {'ok' if installs else 'failed'}（{len(installs)} 件）")
failed = not installs
if shutil.which("claude") is None:
    print("claude の CLI: failed")
    print("PATH に claude が無い")
    failed = True
else:
    # 起動の実測の最大（数秒）の 10 倍を切り上げた上限で打ち切る
    listed = subprocess.run(
        ["claude", "plugin", "list"], capture_output=True, text=True, timeout=60, check=False
    )
    found = listed.returncode == 0 and common.PLUGIN in listed.stdout
    print(f"claude の CLI: {'ok' if found else 'failed'}")
    if not found:
        print(f"claude plugin list: {listed.stderr}")
        failed = True
sys.exit(1 if failed else 0)
