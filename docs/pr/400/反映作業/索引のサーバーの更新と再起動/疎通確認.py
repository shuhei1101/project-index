"""索引のサーバーの管理の MCP・文書の MCP・クローンに、読み取りだけでつながるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

failed = False
for label, check in (
    ("管理の MCP の status", common.status),
    ("文書の MCP の search_docs", common.shared.effect_violations),
    ("クローンの HEAD", common.clone_head),
):
    try:
        common.shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(f"{common.ADMIN_MCP} / {common.shared.DOCS_MCP} / {common.CLONE}: {error}")
sys.exit(1 if failed else 0)
