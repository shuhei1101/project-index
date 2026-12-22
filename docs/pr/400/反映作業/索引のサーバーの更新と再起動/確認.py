"""起動し直した索引のサーバーで、映像・音声のエフェクトの検索に違反の行が無いことを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 全配信元の読み込みの実測は 28〜60 秒。その 3 倍を 5 秒の間隔で待つ（全体の上限 240 秒に収まる）。
# この待ちが再試行を兼ねるため、1 回ごとの取得では再試行しない
INTERVAL_SEC = 5
WAIT_SEC = 180

deadline = time.monotonic() + WAIT_SEC
last = ""
while True:
    try:
        status = common.status()
        head = common.clone_head()
        # 起動し直した後のコードで、配信元の読み込みを終えている
        if status["commit"] == head and not status["loading"]:
            total, violations = common.shared.effect_violations()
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
# 0 件の検索は、違反が無いことの確認にならない
if total == 0 or violations:
    print(f"エフェクトの検査: failed（文書 {total} 件・違反 {len(violations)} 件）")
    print("\n".join(violations[:3]))
    sys.exit(1)
print(f"エフェクトの検査: ok（文書 {total} 件・違反 0 件）")
