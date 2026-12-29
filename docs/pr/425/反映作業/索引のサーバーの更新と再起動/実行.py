"""マージで develop に入った修正を、稼働中の索引のサーバーへ有効にする。

起動した commit がクローンの HEAD と違うのにクローンが既に最新の場合は、update が起動し直さないため restart を呼ぶ。
"""

import json
import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

# restart は要求を受け付けた時点で応答する。status と同じ上限にする
RESTART_TIMEOUT_SEC = common.shared.STATUS_TIMEOUT_SEC
# 受け付ける引数は、無し（本番）か --dry-run のみ
MAX_ARGV = 2

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    status = common.shared.retry(common.shared.status)
    head = common.clone_head()
    remote = common.shared.retry(common.remote_head)
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / rev-parse HEAD / ls-remote origin develop: {error}")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）: 稼働中のプロセスが起動した commit を、取り込んだ後の commit と比べる
running = status["commit"]
print(f"稼働中のプロセス: pid {status['pid']}・起動した commit {running}")
print(f"クローンの HEAD: {head}")
print(f"リモートの develop: {remote}")
if running == remote:
    print("稼働中のプロセスが更新前か: ok（更新済み）")
    print("索引のサーバーの更新と再起動: skipped")
    sys.exit(0)
print("稼働中のプロセスが更新前か: ok（更新前）")
print("適用: update を 1 回呼び、restarting: false で移し替えも要らなければ restart を呼ぶ")
if dry_run:
    print("索引のサーバーの更新と再起動: changed")
    sys.exit(0)

# 適用: update・restart は冪等でないため再試行しない。
# update はサーバー側で各コマンドを打ち切るため、全体の残り時間まで応答を待つ。
# 応答の前に打ち切った場合も、再実行が稼働中のプロセスの commit から続きを判定する
try:
    result = common.shared.call_tool(
        common.shared.ADMIN_MCP, "update", {}, timeout=common.shared.TOTAL_SEC
    )
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの更新: failed")
    print(f"POST {common.shared.ADMIN_MCP} update: {error}")
    sys.exit(1)
outcome = result.get("structuredContent") or {}
print(json.dumps(outcome, ensure_ascii=False))
if result.get("isError") or outcome.get("migration_needed"):
    print("索引のサーバーの更新: failed")
    print(f"POST {common.shared.ADMIN_MCP} update")
    print(result.get("content"))
    sys.exit(1)
if outcome.get("restarting"):
    print("索引のサーバーの更新と再起動: changed")
    sys.exit(0)
# 取り込む commit が無く、稼働中のプロセスのみが更新前
try:
    restarted = common.shared.call_tool(
        common.shared.ADMIN_MCP, "restart", {}, timeout=RESTART_TIMEOUT_SEC
    )
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの再起動: failed")
    print(f"POST {common.shared.ADMIN_MCP} restart: {error}")
    sys.exit(1)
print(json.dumps(restarted.get("structuredContent"), ensure_ascii=False))
if restarted.get("isError"):
    print("索引のサーバーの再起動: failed")
    print(f"POST {common.shared.ADMIN_MCP} restart")
    print(restarted.get("content"))
    sys.exit(1)
print("索引のサーバーの更新と再起動: changed")
