"""索引のサーバーがこの作業 PR の変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻ったことを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

try:
    head = common.retry(common.clone_head)
    included = common.includes_change(head)
except Exception as error:  # noqa: BLE001
    print("クローンの HEAD: failed")
    print(f"git -C {common.CLONE} rev-parse HEAD / ls-tree: {error}")
    sys.exit(1)
if not included:
    print("クローンの HEAD: failed")
    print(f"{head} に {common.NEW_FILE} が無い（マージした変更を取り込んでいない）")
    sys.exit(1)
print(f"クローンの HEAD: ok（{head}）")
if not common.BEFORE_FILE.is_file():
    print("再起動の前の状態の記録: failed")
    print(f"{common.BEFORE_FILE} が無い（実行のスクリプトが記録していない）")
    sys.exit(1)
# 稼働中の commit・読み込みの終わり・配信元の状態は、共通のスクリプトが上限まで待って比べる
code = common.restart_check.main(["verify", str(common.BEFORE_FILE), "--commit", head])
print(f"再起動の後の配信元の状態: {'ok' if code == 0 else 'failed'}")
sys.exit(code)
