"""索引のサーバーが、この作業 PR の変更を含むクローンの HEAD の commit で起動していることを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 全配信元の読み込みの実測は 28〜60 秒。全体の上限 240 秒から、最後の 1 周
# （status 40 秒・git 2 回で 40 秒）を引いた 160 秒まで、5 秒の間隔で待つ。
# この待ちが再試行を兼ねるため、1 回ごとの取得では再試行しない
INTERVAL_SEC = 5
WAIT_SEC = 160

deadline = time.monotonic() + WAIT_SEC
last = ""
while True:
    try:
        status = common.shared.status()
        head = common.clone_head()
        included = common.includes_change(status["commit"])
        # マージした変更を含むコードで起動し直し、配信元の読み込みを終えている
        if included and status["commit"] == head and not status["loading"]:
            break
        last = (
            f"起動した commit {status['commit']}・クローンの HEAD {head}・"
            f"{common.CHANGED_FILE} の {common.NEW_FUNCTION} の有無 {included}・loading {status['loading']}"
        )
    except Exception as error:  # noqa: BLE001
        last = str(error)
    if time.monotonic() >= deadline:
        print("索引のサーバーの起動: failed")
        print(f"POST {common.shared.ADMIN_MCP} status を {WAIT_SEC} 秒待った。最後の結果: {last}")
        sys.exit(1)
    time.sleep(INTERVAL_SEC)
print(f"索引のサーバーの起動: ok（起動した commit {head}）")
