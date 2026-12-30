"""配信元の設定を検査して再起動の前の状態を記録し、マージで develop に入った修正を稼働中の索引のサーバーへ有効にする。

起動した commit がクローンの HEAD と違うのにクローンが既に最新の場合は、update が再起動しないため restart を呼ぶ。
"""

import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

# 適用で呼ぶ管理の MCP のツール（どちらも引数なし）。前から順に呼ぶ
TOOLS = ("update", "restart")

# 受け付ける引数は、無し（本番）か --dry-run のみ
args = sys.argv[1:]
if args not in ([], ["--dry-run"]):
    print("前提確認: failed")
    print(f"受け付けない引数: {args}")
    sys.exit(1)

# 前提確認
try:
    status = shared.retry(shared.status)
    head = shared.retry(shared.clone_head)
    remote = shared.retry(shared.remote_head)
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / rev-parse HEAD / ls-remote origin develop: {error}")
    sys.exit(1)
running = status["commit"]
# 更新前のプロセスが起動の読み込みの途中: 再起動の前の状態を正しく記録できない
if running != remote and status["loading"]:
    print("前提確認: failed")
    print("配信元の読み込みが終わっていない（loading: true）。終わった後に再度実行する")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）: 稼働中のプロセスが起動した commit を、取り込んだ後の commit と比べる
print(f"稼働中のプロセス: pid {status['pid']}・起動した commit {running}")
print(f"クローンの HEAD: {head}")
print(f"リモートの develop: {remote}")
# 適用で呼ぶツールの引数の照合: 更新前のサーバーの --dry-run のみ、不一致を missing にして続ける
try:
    schemas = shared.retry(shared.tool_schemas)
    checked = {name: shared.argument_problems(schemas, name, {}) for name in TOOLS}
except Exception as error:  # noqa: BLE001
    print("引数の照合: failed")
    print(f"POST {shared.ADMIN_MCP} tools/list / import jsonschema: {error!r}")
    sys.exit(1)
tolerated = bool(args) and running != remote
for name, problems in checked.items():
    outcome = "ok" if not problems else "missing" if tolerated else "failed"
    print(f"{name} の引数の照合: {outcome}")
    for problem in problems:
        print(f"  {problem}")
if any(checked.values()) and not tolerated:
    sys.exit(1)
if running == remote:
    print("稼働中のプロセスが更新前か: ok（更新済み）")
    print("索引のサーバーの更新と再起動: skipped")
    sys.exit(0)
print("稼働中のプロセスが更新前か: ok（更新前）")
# 再起動の後のコードで配信元の設定を検査する。--dry-run は一時フォルダに記録し、本番の記録を変えない
with tempfile.TemporaryDirectory() as directory:
    file = Path(directory) / "before.json" if args else shared.BEFORE_FILE
    try:
        recorded = shared.record_before(file)
    except Exception as error:  # noqa: BLE001
        print("配信元の設定の検査と状態の記録: failed")
        print(f"uv run python scripts/restart_check.py record: {error}")
        sys.exit(1)
    if recorded.returncode != 0:
        print("配信元の設定の検査と状態の記録: failed")
        print("uv run python scripts/restart_check.py record")
        print(recorded.stdout + recorded.stderr)
        sys.exit(1)
    before = json.loads(file.read_text(encoding="utf-8"))
print("配信元の設定の検査: ok")
excluded = sum(len(kinds) for kinds in before.values())
print(
    f"記録する状態: 配信中の配信元 {len(before)} 件・除外した行 {excluded} 件 → {shared.BEFORE_FILE}"
)
print("再起動の前の状態の記録: changed")
print("適用: update を 1 回呼び、restarting: false で移し替えも要らなければ restart を呼ぶ")
if args:
    print("索引のサーバーの更新と再起動: changed")
    sys.exit(0)

# 適用
# update・restart は冪等でないため再試行しない。応答の前に打ち切った場合も、
# 再実行が稼働中のプロセスの commit から続きを判定する
for name in TOOLS:
    try:
        result = shared.call_tool(name, timeout=shared.TOTAL_SEC)
    except Exception as error:  # noqa: BLE001
        print("索引のサーバーの更新と再起動: failed")
        print(f"POST {shared.ADMIN_MCP} {name}: {error}")
        sys.exit(1)
    outcome = result.get("structuredContent") or {}
    print(f"{name}: {json.dumps(outcome, ensure_ascii=False)}")
    if result.get("isError") or outcome.get("migration_needed"):
        print("索引のサーバーの更新と再起動: failed")
        print(f"POST {shared.ADMIN_MCP} {name}")
        print(result.get("content"))
        sys.exit(1)
    # update が再起動した: 取り込む commit が無かった場合のみ restart へ進む
    if outcome.get("restarting"):
        break
print("索引のサーバーの更新と再起動: changed")
