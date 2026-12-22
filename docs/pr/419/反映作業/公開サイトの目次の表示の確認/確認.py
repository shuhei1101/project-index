"""develop の最新の commit のビルドが成功し、公開サイトの目次のページに表があることを確認する。"""

import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# 全体の上限 240 秒から、最後の 1 周の読み取り 4 回（各 10 秒）を引いて切り下げる。
# この待ちが再試行を兼ねるため、1 回ごとの取得では再試行しない
INTERVAL_SEC = 10
WAIT_SEC = 180

deadline = time.monotonic() + WAIT_SEC
last = ""
while True:
    try:
        head = common.develop_head()
        state, commit = common.latest_build()
        missing = [name for name in common.PAGES if "<table" not in common.page(name)]
        if state == "built" and commit == head and not missing:
            break
        last = f"ビルド {state}・{commit}、develop {head}、表の無いページ {missing}"
    except Exception as error:  # noqa: BLE001
        last = str(error)
    if time.monotonic() >= deadline:
        print("公開サイトの目次: failed")
        print(f"{WAIT_SEC} 秒待った。最後の結果: {last}")
        sys.exit(1)
    time.sleep(INTERVAL_SEC)
print(f"公開サイトのビルド: ok（{head}）")
for name in common.PAGES:
    print(f"{common.SITE}/{name}/: ok（200・目次の表あり）")
