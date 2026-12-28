"""端末の設定の version と timeouts を、移し替える前の内容へ戻す（サーバーの更新と再起動は、変更を戻す PR をマージした後に実行する）。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

backup = shared.find_backup(lambda text: shared.settings_version(text) == "1")
if backup is None:
    print("退避したファイル: failed")
    print(f"{shared.BACKUP_DIR} に version 1 のバックアップが無い")
    sys.exit(1)
print(f"退避したファイル: ok（{backup}）")
before = backup.read_text(encoding="utf-8")
current = shared.SETTINGS.read_text(encoding="utf-8")
if shared.settings_version(current) == "1":
    print("端末の設定の書き戻し: skipped")
    sys.exit(0)
# 現在の内容が適用の直後と同じ場合のみ、ファイル全体を書き戻す
try:
    if current != shared.add_old_waits(shared.migrated(before)):
        msg = "適用の後に端末の設定が書き換えられている。version と timeouts を手で戻す"
        raise RuntimeError(msg)
    shared.replace_settings(current, before)
except Exception as error:  # noqa: BLE001
    print("端末の設定の書き戻し: failed")
    print(error)
    sys.exit(1)
print("端末の設定の書き戻し: changed")
