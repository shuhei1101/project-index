"""変更前の値を削除した後のログで、書き込みの要求 100 件以上の期間に、期限の超過が無いことを確認する。"""

import json
import re
import sys
from pathlib import Path

SETTINGS = Path("/home/shuhei2441/.config/project-index/settings.yaml")
LOG_DIR = Path("/home/shuhei2441/.local/state/project-index/logs")
# 変更前の値として端末の設定に記載したキー
INTERIM = re.compile(
    r"^\s+(?:docs_mcp_response_sec|docs_mcp_write_deadline_sec|source_load_sec"
    r"|write_api_response_sec|write_api_write_deadline_sec):",
    re.MULTILINE,
)
# 起動の始めに 1 回だけ出る行。最後の行を、稼働中のプロセスの起動とみなす
STARTED = "古い会話の記録を削除した"
WRITES = re.compile(
    r"tool=(?P<tool>write_docs|delete_docs|commit_documents) .*"
    r"elapsed=(?P<elapsed>[\d.]+) .*outcome=(?P<outcome>\w+)"
)
TIMED_OUT = ("git が待ち時間の上限を超えた", "スクリプトを制限時間で止めた")
# 書き込みの期限と応答の上限のキー。スクリプト 1 回・git 1 回の上限による時間切れは対象にしない
LIMIT_KEYS = re.compile(
    r"timeouts\.(?:docs_mcp_response|docs_mcp_write_deadline"
    r"|write_api_response|write_api_write_deadline)_sec"
)
# 新しい期限の下限（変更前の値）。これ以上かかって失敗した要求を、期限の超過とみなす
OLD_DEADLINE_SEC = 32
REQUIRED = 100

if INTERIM.search(SETTINGS.read_text(encoding="utf-8")):
    print("端末の設定: failed（変更前の値のキーが残っている）")
    sys.exit(1)
print("端末の設定: ok")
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
target = rows[starts[-1] if starts else 0 :]
writes = [(ts, found, message) for ts, message in target if (found := WRITES.search(message))]
exceeded = [
    f"  {ts} {message}"
    for ts, message in target
    if message.startswith(TIMED_OUT) and LIMIT_KEYS.search(message)
] + [
    f"  {ts} {message}"
    for ts, found, message in writes
    if found["outcome"] != "ok" and float(found["elapsed"]) >= OLD_DEADLINE_SEC
]
print(f"集計した期間: {target[0][0]} 〜 {target[-1][0]}" if target else "記録なし")
print(f"期限の超過: {len(exceeded)} 件")
print("\n".join(exceeded))
if len(writes) < REQUIRED:
    print("書き込みの要求の件数: pending")
    print(f"集まった件数 {len(writes)} 件・必要な件数 {REQUIRED} 件")
    sys.exit(0)
print(f"書き込みの要求の件数: ok（{len(writes)} 件）")
print(f"書き込みの所要時間: {'failed' if exceeded else 'ok'}")
sys.exit(1 if exceeded else 0)
