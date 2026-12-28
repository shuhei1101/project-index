"""上限の半分を超えた待ちの記録が無いことを、書き込みの要求が 100 件以上ある期間のログで確認する。"""

import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

LOG_DIR = Path("/home/shuhei2441/.local/state/project-index/logs")
# 記録するログの行（共通の timeouts.py・git.py・child_process.py が出す）
LONG_WAIT = "上限に対して長くかかった"
TIMED_OUT = ("git が待ち時間の上限を超えた", "スクリプトを制限時間で止めた")
# 起動の始めに 1 回だけ出る行。最後の行を、稼働中のプロセスの起動とみなす
STARTED = "古い会話の記録を削除した"
WRITES = re.compile(r"tool=(?:write_docs|delete_docs|commit_documents) ")
REQUIRED = 100

try:
    commit = shared.retry(shared.status)["commit"]
    merged = shared.has_change(commit)
except Exception as error:  # noqa: BLE001
    print("稼働中の commit: failed")
    print(f"{shared.ADMIN_MCP} / git -C {shared.CLONE} show: {error}")
    sys.exit(1)
print(f"稼働中の commit: {'ok' if merged else 'failed'}（{commit}）")
if not merged:
    print("稼働中のサーバーがマージした変更を含まない")
    sys.exit(1)
rows = []
for file in LOG_DIR.glob("project-index.log*"):
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
            rows.append((str(row["ts"]), str(row["msg"])))
        except ValueError, KeyError, TypeError:
            continue
rows.sort()
starts = [index for index, (_, message) in enumerate(rows) if message.startswith(STARTED)]
# 起動の行がローテーションで消えていれば、残っているログは全て稼働中のプロセスの記録
first = starts[-1] if starts else 0
excluded = sum(1 for _, message in rows[:first] if WRITES.search(message))
target = rows[first:]
count = sum(1 for _, message in target if WRITES.search(message))
long = [
    f"  {ts} {message}" for ts, message in target if message.startswith((LONG_WAIT, *TIMED_OUT))
]
print(f"集計した期間: {target[0][0]} 〜 {target[-1][0]}（起動 1 回）" if target else "記録なし")
print(f"除外した記録: {excluded} 件（稼働中のプロセスより前の起動）")
print(f"上限の半分を超えた待ち: {len(long)} 件")
print("\n".join(long))
if count < REQUIRED:
    print("書き込みの要求の件数: pending")
    print(f"集まった件数 {count} 件・必要な件数 {REQUIRED} 件")
    sys.exit(0)
print(f"書き込みの要求の件数: ok（{count} 件）")
print(f"待ちの所要時間: {'failed' if long else 'ok'}")
sys.exit(1 if long else 0)
