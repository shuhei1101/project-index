"""端末の設定に変更前の待ちの値が無く、再起動の前に配信していた配信元が全て配信に戻ったことを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

values = shared.timeout_values(shared.SETTINGS.read_text(encoding="utf-8"))
left = sorted(set(values) & set(shared.OLD_WAITS))
print(f"変更前の待ちの値: {'failed' if left else 'ok'}（残っているキー {left}）")
code = shared.verify_restarted()
sys.exit(1 if left else code)
