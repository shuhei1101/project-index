"""導入済みのプラグインの全ての導入先が、マージした待ち時間の値を持つことを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

failed = False
for install in common.installs():
    found = common.problems(install)
    print(f"{common.label(install)}: {'failed' if found else 'ok'}")
    for problem in found:
        print(f"  {problem}")
    failed = failed or bool(found)
sys.exit(1 if failed else 0)
