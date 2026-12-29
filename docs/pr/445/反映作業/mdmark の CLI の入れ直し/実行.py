"""管理の MCP の update を呼び、端末の mdmark の CLI をマージ後の既定の参照で入れ直す。"""

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cli  # noqa: E402
import shared  # noqa: E402

# 受け付ける引数は、無し（本番）か --dry-run のみ
args = sys.argv[1:]
if args not in ([], ["--dry-run"]):
    print("前提確認: failed")
    print(f"受け付けない引数: {args}")
    sys.exit(1)

# 前提確認
try:
    running = str(shared.retry(shared.status)["commit"])
    tracked = shared.tracked_version(running)
    current = cli.version()
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / git show / mdmark --version: {error}")
    sys.exit(1)
# 更新前のコードの update は、更新前の既定値で入れ直す
if tracked != shared.EXPECTED_VERSION:
    print("前提確認: failed")
    print(
        f"起動した commit {running} の既定の参照が {tracked}。先に「索引のサーバーの更新と再起動」を実行する"
    )
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
print(f"mdmark の CLI: {current} → {shared.EXPECTED_VERSION}")
if current == shared.EXPECTED_VERSION:
    print("mdmark の CLI の入れ直し: skipped")
    sys.exit(0)
if args:
    print("mdmark の CLI の入れ直し: changed")
    sys.exit(0)

# 適用: update は冪等でないため再試行しない。サーバー側で各コマンドを打ち切るため、全体の残り時間まで待つ
try:
    result = shared.call_tool("update", timeout=shared.TOTAL_SEC)
except Exception as error:  # noqa: BLE001
    print("mdmark の CLI の入れ直し: failed")
    print(f"POST {shared.ADMIN_MCP} update: {error}")
    sys.exit(1)
outcome = result.get("structuredContent") or {}
print(json.dumps(outcome, ensure_ascii=False))
if result.get("isError") or (outcome.get("mdmark") or {}).get("reinstalled") is not True:
    print("mdmark の CLI の入れ直し: failed")
    print(f"POST {shared.ADMIN_MCP} update")
    print(result.get("content"))
    sys.exit(1)
print("mdmark の CLI の入れ直し: changed")
