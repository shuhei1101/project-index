"""マージで develop に入った修正を、管理の MCP の update で稼働中の索引のサーバーへ取り込んで起動し直す。"""

import json
import sys

sys.dont_write_bytecode = True

from common import ADMIN_MCP, CLONE, call_admin, git, has_fix, read_status  # noqa: E402

# update は git pull・uv sync・migrate --plan・npm install -g を各 300 秒で打ち切るため、その合計 1200 秒に余裕を持たせる
UPDATE_TIMEOUT_SEC = 1260
# 他の作業の fetch に置き換えられない、この作業に固有の ref
TARGET_REF = "refs/reflection/post-write-judge"
# 受け付ける引数は無し（本番）か --dry-run のみ
MAX_ARGV = 2

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    status = read_status()
    git("fetch", "--quiet", "--no-write-fetch-head", "origin", f"+refs/heads/develop:{TARGET_REF}")
    merged = has_fix(TARGET_REF)
    running = str(status["commit"])
    fixed = has_fix(running)
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"POST {ADMIN_MCP} status / git -C {CLONE}: {error}")
    sys.exit(1)
if merged:
    print("前提確認: ok")
else:
    print("前提確認: failed")
    print("origin/develop に修正が無い（PR #417 がマージされていない）")
    # dry-run は、マージの前でも計画の出力まで確認する
    if not dry_run:
        sys.exit(1)

# 計画（--dry-run もここを通る）: 稼働中のプロセスが起動した commit が修正を含むか
print(
    f"稼働中の commit: {running}（修正を{'含む' if fixed else '含まない'}）・pid: {status['pid']}"
)
print(f"取り込む commit（{CLONE}）:")
print(
    git("log", "--oneline", f"HEAD..{TARGET_REF}")
    or "（無し。update は稼働中の commit が古ければ起動し直す）"
)
if fixed:
    print("索引のサーバーの更新: skipped")
    sys.exit(0)
if dry_run:
    print("索引のサーバーの更新: changed")
    sys.exit(0 if merged else 1)

# 適用: update を 1 回呼ぶ（冪等でないため再試行しない）
try:
    result = call_admin("update", {}, UPDATE_TIMEOUT_SEC)
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの更新: failed")
    print(f"POST {ADMIN_MCP} update: {error}")
    sys.exit(1)
outcome = result.get("structuredContent") or {}
print(json.dumps(outcome, ensure_ascii=False))
# 取り込んで起動し直し始めたときのみ成功にする
if result.get("isError") or not outcome.get("restarting") or outcome.get("migration_needed"):
    print("索引のサーバーの更新: failed")
    print(f"POST {ADMIN_MCP} update")
    print(result.get("content"))
    sys.exit(1)
print("索引のサーバーの更新: changed")
