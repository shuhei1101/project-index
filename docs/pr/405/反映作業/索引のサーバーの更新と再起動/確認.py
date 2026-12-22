"""起動し直した索引のサーバーが、キャッシュの内訳と上限を稼働中の記録に出力することを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 全配信元の読み込みの実測は 28〜60 秒で、稼働中の記録は起動から 60 秒ごとに出力される。
# 遅い方の 60 秒の 3 倍を 5 秒の間隔で待つ（全体の上限 240 秒に収まる）。
# この待ちが再試行を兼ねるため、1 回ごとの取得では再試行しない
INTERVAL_SEC = 5
WAIT_SEC = 180

deadline = time.monotonic() + WAIT_SEC
last = ""
while True:
    try:
        status = common.status()
        head = common.clone_head()
        record = common.last_runtime_record()
        # 起動し直した後のコードで配信元の読み込みを終え、上限を持つ記録を出力している
        if (
            status["commit"] == head
            and not status["loading"]
            and record is not None
            and "cache_limit_mb=" in record["msg"]
        ):
            break
        last = (
            f"起動した commit {status['commit']}・クローンの HEAD {head}・"
            f"loading {status['loading']}・最後の記録 {record and record['msg']}"
        )
    except Exception as error:  # noqa: BLE001
        last = str(error)
    if time.monotonic() >= deadline:
        print("稼働中の記録のキャッシュの上限: failed")
        print(f"{common.ADMIN_MCP} と {common.LOG_FILE} を {WAIT_SEC} 秒待った。最後の結果: {last}")
        sys.exit(1)
    time.sleep(INTERVAL_SEC)
print(f"索引のサーバーの起動: ok（起動した commit {head}）")
print(f"稼働中の記録のキャッシュの上限: ok（{record['ts']} {record['msg']}）")
if not isinstance(record.get("cache"), list):
    print("稼働中の記録のキャッシュの内訳: failed")
    print(f"{common.LOG_FILE}: 項目 cache が配列でない: {record.get('cache')!r}")
    sys.exit(1)
print(f"稼働中の記録のキャッシュの内訳: ok（{len(record['cache'])} 行）")
