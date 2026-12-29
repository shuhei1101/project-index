"""起動し直した索引のサーバーの書き込みの API が、50 件を超える要求を受け付けることを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 全配信元の読み込みの実測は 28〜60 秒。その 3 倍を 5 秒の間隔で待つ（全体の上限 240 秒に収まる）。
# この待ちが再試行を兼ねるため、1 回ごとの取得では再試行しない
INTERVAL_SEC = 5
WAIT_SEC = 180
# write_docs・delete_docs の上限の 50 件を 1 件超える件数
COUNT = 51
NOT_FOUND = 404

deadline = time.monotonic() + WAIT_SEC
last = ""
while True:
    try:
        status = common.status()
        head = common.clone_head()
        # 起動し直した後のコードで、配信元の読み込みを終えている
        if status["commit"] == head and not status["loading"]:
            code, body = common.replace_missing(COUNT)
            break
        last = f"起動した commit {status['commit']}・クローンの HEAD {head}・loading {status['loading']}"
    except Exception as error:  # noqa: BLE001
        last = str(error)
    if time.monotonic() >= deadline:
        print("索引のサーバーの起動: failed")
        print(f"POST {common.ADMIN_MCP} status を {WAIT_SEC} 秒待った。最後の結果: {last}")
        sys.exit(1)
    time.sleep(INTERVAL_SEC)
print(f"索引のサーバーの起動: ok（起動した commit {head}）")
# 件数の上限の違反なら 400、件数の確認を通れば文書が無いことを示す 404
if code != NOT_FOUND:
    print(f"{COUNT} 件の試しの書き込み: failed（HTTP {code}）")
    print(f"POST {common.WRITE_API}: {body[:1000]}")
    sys.exit(1)
print(f"{COUNT} 件の試しの書き込み: ok（HTTP {code}）")
