"""索引のサーバーがこの作業 PR の変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻ったことを確認する。"""

import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

try:
    head = shared.retry(shared.clone_head)
    tracked = shared.tracked_version(head)
except Exception as error:  # noqa: BLE001
    print("クローンの HEAD: failed")
    print(f"git -C {shared.CLONE} rev-parse HEAD / show: {error}")
    sys.exit(1)
if tracked != shared.EXPECTED_VERSION:
    print("クローンの HEAD: failed")
    print(f"{head} の {shared.VERSION_FILE} が {tracked}（マージした変更を取り込んでいない）")
    sys.exit(1)
print(f"クローンの HEAD: ok（{head}）")
# 稼働中の commit・読み込みの終わり・配信元の状態は、共通のスクリプトが上限まで待って比べる
with tempfile.TemporaryDirectory() as directory:
    before = shared.BEFORE_FILE
    # 先にほかの作業が再起動していて、実行のスクリプトが skipped で終わった: 空の記録で commit と loading のみを確認する
    if not before.is_file():
        print("再起動の前との比較: skipped（記録が無い。先に再起動した作業の確認が比較する）")
        before = Path(directory) / "before.json"
        before.write_text("{}", encoding="utf-8")
    code = shared.restart_check.main(["verify", str(before), "--commit", head])
print(f"再起動の後の配信元の状態: {'ok' if code == 0 else 'failed'}")
sys.exit(code)
