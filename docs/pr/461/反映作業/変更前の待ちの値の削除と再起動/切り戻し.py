"""端末の設定に変更前の待ちの値を再び記載し、索引のサーバーを再起動する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

backup = shared.find_backup(shared.has_old_waits)
if backup is None:
    print("退避したファイル: failed")
    print(f"{shared.BACKUP_DIR} に、変更前の待ちの値を持つバックアップが無い")
    sys.exit(1)
print(f"退避したファイル: ok（{backup}）")
current = shared.SETTINGS.read_text(encoding="utf-8")
restored = shared.add_old_waits(current)
if restored == current:
    print("変更前の待ちの値の書き戻し: skipped")
    sys.exit(0)
try:
    shared.validate(restored)
    shared.replace_settings(current, restored)
    print("変更前の待ちの値の書き戻し: changed")
    shared.call_once("restart")
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの再起動: failed")
    print(error)
    sys.exit(1)
print("索引のサーバーの再起動: changed")
