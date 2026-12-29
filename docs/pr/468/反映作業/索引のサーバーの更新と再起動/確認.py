"""索引のサーバーがマージした変更を含む commit で起動し、端末の設定に変更前の上限があることを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

text = shared.SETTINGS.read_text(encoding="utf-8")
kept = shared.has_old_waits(text)
print(f"変更前の上限: {'ok' if kept else 'failed'}（timeouts {shared.timeout_values(text)}）")
code = shared.verify_restarted()
sys.exit(code if kept else 1)
