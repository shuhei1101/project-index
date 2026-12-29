"""索引のサーバーの管理の MCP・書き込みの API・クローンに、読み取りだけでつながるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

NOT_FOUND = 404


def write_api() -> None:
    """書き込みの API が、無い ID の試しの書き込み 1 件を 404 で断ることを確認する。"""
    code, body = common.replace_missing(1)
    if code != NOT_FOUND:
        msg = f"HTTP {code}: {body[:500]}"
        raise RuntimeError(msg)


failed = False
for label, target, check in (
    ("管理の MCP の status", common.ADMIN_MCP, common.status),
    ("書き込みの API の試しの書き込み", common.WRITE_API, write_api),
    ("クローンの HEAD", common.CLONE, common.clone_head),
):
    try:
        common.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(f"{target}: {error}")
sys.exit(1 if failed else 0)
