"""3 件が配信元 aituber-assets の文書として検索でき、違反の行が付かないことを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 登録の直コミットが索引に反映されるまでを、2 秒の間隔で 10 回まで待つ
INTERVAL_SEC = 2
ATTEMPTS = 10

found = {"items": [], "notes": []}
last = ""
for _ in range(ATTEMPTS):
    try:
        found = common.search_effects("id", list(common.IDS))
        if len(found.get("items", [])) == len(common.IDS):
            break
    except Exception as error:  # noqa: BLE001
        last = repr(error)
    time.sleep(INTERVAL_SEC)
ids = sorted(item["id"] for item in found.get("items", []))
notes = [
    note for note in found.get("notes") or [] if any(asset_id in note for asset_id in common.IDS)
]
if ids != sorted(common.IDS):
    print("登録した 3 件の検索: failed")
    print(f"POST {common.DOCS_MCP} search_docs: 該当 {ids} {last}")
    sys.exit(1)
print("登録した 3 件の検索: ok")
if notes:
    print("登録した 3 件の検査: failed")
    print("\n".join(notes))
    sys.exit(1)
print("登録した 3 件の検査: ok（違反 0 件）")
