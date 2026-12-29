"""端末の設定の変更前の上限を削除する（サーバーの更新と再起動は、変更を戻す PR をマージした後に実行する）。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

backup = shared.find_backup(
    lambda text: not set(shared.timeout_values(text)) & set(shared.OLD_WAITS)
)
if backup is None:
    print("退避したファイル: failed")
    print(f"{shared.BACKUP_DIR} に、変更前の上限を記載する前のバックアップが無い")
    sys.exit(1)
print(f"退避したファイル: ok（{backup}）")
current = shared.SETTINGS.read_text(encoding="utf-8")
restored = shared.remove_old_waits(current)
if restored == current:
    print("変更前の上限の書き戻し: skipped")
    sys.exit(0)
try:
    shared.validate(restored)
    shared.replace_settings(current, restored)
except Exception as error:  # noqa: BLE001
    print("変更前の上限の書き戻し: failed")
    print(error)
    sys.exit(1)
print("変更前の上限の書き戻し: changed")
