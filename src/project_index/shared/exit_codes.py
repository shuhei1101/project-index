"""`project-index` のコマンドが返す終了コード。"""

from __future__ import annotations

# 端末の設定が無い・違反するとき
EXIT_CONFIG_INVALID = 2
# ポートで待ち受けられないとき
EXIT_PORT_IN_USE = 3
# プロンプトの YAML が無い・違反するとき
EXIT_PROMPT_INVALID = 4
