"""索引のサーバーの管理の MCP・クローン・リモートに、読み取りだけでつながるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

failed = False
for label, check in (
    ("管理の MCP の status", common.shared.status),
    ("クローンの HEAD", common.clone_head),
    ("リモートの develop", common.remote_head),
):
    try:
        common.shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(f"{common.shared.ADMIN_MCP} / {common.CLONE}: {error}")
sys.exit(1 if failed else 0)
