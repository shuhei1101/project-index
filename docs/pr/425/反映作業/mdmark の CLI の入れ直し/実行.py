"""管理の MCP の update を呼び、端末の mdmark の CLI をマージ後の既定の参照で入れ直す。"""

import json
import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

# 受け付ける引数は、無し（本番）か --dry-run のみ
MAX_ARGV = 2

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    running = common.shared.retry(common.running_commit)
    updated = common.includes_change(running)
    version = common.cli_version()
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / ls-tree / mdmark --version: {error}")
    sys.exit(1)
if not updated:
    # 更新前のコードの update は、更新前の既定値で入れ直す
    print("前提確認: failed")
    print(f"起動した commit {running} が更新前。先に「索引のサーバーの更新と再起動」を実行する")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
print(f"mdmark の CLI: {version} → {common.EXPECTED_VERSION}")
if version == common.EXPECTED_VERSION:
    print("mdmark の CLI の入れ直し: skipped")
    sys.exit(0)
if dry_run:
    print("mdmark の CLI の入れ直し: changed")
    sys.exit(0)

# 適用: update は冪等でないため再試行しない。サーバー側で各コマンドを打ち切るため、全体の残り時間まで待つ
try:
    result = common.shared.call_tool(
        common.shared.ADMIN_MCP, "update", {}, timeout=common.shared.TOTAL_SEC
    )
except Exception as error:  # noqa: BLE001
    print("mdmark の CLI の入れ直し: failed")
    print(f"POST {common.shared.ADMIN_MCP} update: {error}")
    sys.exit(1)
outcome = result.get("structuredContent") or {}
print(json.dumps(outcome, ensure_ascii=False))
if result.get("isError") or (outcome.get("mdmark") or {}).get("reinstalled") is not True:
    print("mdmark の CLI の入れ直し: failed")
    print(f"POST {common.shared.ADMIN_MCP} update")
    print(result.get("content"))
    sys.exit(1)
print("mdmark の CLI の入れ直し: changed")
