"""導入済みのプラグイン project-index を、マーケットプレースの最新の commit に更新する。"""

import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

# 更新のコマンド 1 回の上限。取得の実測は数秒で、回線が遅い場合を含めて 90 秒で打ち切る
COMMAND_TIMEOUT_SEC = 90

args = sys.argv[1:]
if args not in ([], ["--dry-run"]):
    print("前提確認: failed")
    print(f"受け付けない引数: {args}")
    sys.exit(1)
installs = common.installs()
if not installs:
    print("前提確認: failed")
    print(f"{common.INSTALLED} に {common.PLUGIN} が無い")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
old = [install for install in installs if common.problems(install)]
for install in installs:
    print(f"導入先: {common.label(install)}（{'更新前' if install in old else '更新済み'}）")
if not old:
    print("プラグインの更新: skipped")
    sys.exit(0)
if args:
    print("プラグインの更新: changed")
    sys.exit(0)


def run(command: list[str], cwd: str | None = None) -> None:
    """コマンドを 1 回実行し、失敗したら止める。"""
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SEC, cwd=cwd, check=False
    )
    if result.returncode != 0:
        print("プラグインの更新: failed")
        print(f"{' '.join(command)}: {result.stdout}{result.stderr}")
        sys.exit(1)


# 適用: マーケットプレースを取得し直してから、導入先のスコープごとに更新する
run(["claude", "plugin", "marketplace", "update", common.PLUGIN.split("@")[1]])
for install in old:
    run(
        ["claude", "plugin", "update", common.PLUGIN, "--scope", install["scope"]],
        cwd=install.get("projectPath"),
    )
print("プラグインの更新: changed")
