"""端末の設定から変更前の待ちの値を削除して索引のサーバーを再起動し、既定の待ち時間を有効にする。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402
from sessions import old_sessions  # noqa: E402

dry_run = shared.parse_dry_run()
# 前提確認
try:
    status = shared.retry(shared.status)
    before = shared.SETTINGS.read_text(encoding="utf-8")
    after = shared.remove_old_waits(before)
    merged = shared.has_change(status["commit"])
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / git show / {shared.SETTINGS}: {error}")
    sys.exit(1)
# 前の作業『索引のサーバーの更新と設定の移し替えと再起動』の適用で満たされる前提
if not merged or shared.settings_version(before) != "2":
    print(f"前の作業の適用: {'missing' if dry_run else 'failed'}")
    print("稼働中のサーバーか端末の設定が、マージした変更へ更新されていない")
    sys.exit(0 if dry_run else 1)
if status["loading"]:
    print("前提確認: failed")
    print("配信元の読み込みが終わっていない（loading: true）。終わった後に再度実行する")
    sys.exit(1)
try:
    shared.validate(after)
    remaining = old_sessions()
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(error)
    sys.exit(1)
if remaining:
    print("プラグインの更新より前に起動したセッション: failed")
    print("\n".join(remaining))
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
if not shared.check_arguments(("restart",), tolerated=False):
    sys.exit(1)
if after == before:
    print("変更前の待ちの値の削除: skipped")
    print("索引のサーバーの再起動: skipped")
    sys.exit(0)
shared.show_diff(before, after)
if dry_run:
    print("変更前の待ちの値の削除: changed")
    print("索引のサーバーの再起動: changed")
    sys.exit(0)

# 適用
try:
    shared.record_before(status)
    backup = shared.replace_settings(before, after)
    print(f"変更前の待ちの値の削除: changed（バックアップ {backup}）")
    shared.call_once("restart")
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの再起動: failed")
    print(error)
    sys.exit(1)
print("索引のサーバーの再起動: changed")
