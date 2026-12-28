"""索引のサーバーがマージした変更を含む commit で起動し、端末の設定が version 2 で変更前の待ちの値を持つことを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

text = shared.SETTINGS.read_text(encoding="utf-8")
version = shared.settings_version(text)
values = shared.timeout_values(text)
migrated = version == "2" and shared.has_old_waits(text)
print(f"端末の設定: {'ok' if migrated else 'failed'}（version {version}・timeouts {values}）")
code = shared.verify_restarted()
sys.exit(code if migrated else 1)
