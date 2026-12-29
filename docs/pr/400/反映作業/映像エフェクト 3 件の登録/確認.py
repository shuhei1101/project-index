"""3 件が配信元 aituber-assets の文書として検索でき、違反の行が付かないことを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 登録の直コミットが索引に反映されるまでを、2 秒の間隔で 10 回まで待つ。
# 1 回の上限 10 秒と合わせて最大 120 秒で、全体の上限 240 秒に収まる。この待ちが再試行を兼ねる
INTERVAL_SEC = 2
ATTEMPTS = 10

ids: list[str] = []
notes: list[str] = []
last = ""
for _ in range(ATTEMPTS):
    try:
        ids, notes = common.shared.search_assets("id", common.IDS)
        if len(ids) == len(common.IDS):
            break
    except Exception as error:  # noqa: BLE001
        last = repr(error)
    time.sleep(INTERVAL_SEC)
notes = [note for note in notes if any(asset_id in note for asset_id in common.IDS)]
if sorted(ids) != sorted(common.IDS):
    print("登録した 3 件の検索: failed")
    print(f"POST {common.shared.DOCS_MCP} search_docs: 該当 {ids} {last}")
    sys.exit(1)
print("登録した 3 件の検索: ok")
if notes:
    print("登録した 3 件の検査: failed")
    print("\n".join(notes))
    sys.exit(1)
print("登録した 3 件の検査: ok（違反 0 件）")
