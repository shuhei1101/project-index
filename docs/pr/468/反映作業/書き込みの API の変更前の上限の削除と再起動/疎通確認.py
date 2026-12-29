"""索引のサーバーの管理の MCP・クローン・リモート・端末の設定に、読み取りだけでつながるかを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

failed = False
for label, check in (
    ("管理の MCP の status", shared.status),
    ("クローンの HEAD", shared.clone_head),
    ("リモートの develop", shared.remote_head),
    ("端末の設定の検証", lambda: shared.validate(shared.SETTINGS.read_text(encoding="utf-8"))),
):
    try:
        shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(f"{shared.ADMIN_MCP} / {shared.CLONE} / {shared.SETTINGS}: {error}")
sys.exit(1 if failed else 0)
