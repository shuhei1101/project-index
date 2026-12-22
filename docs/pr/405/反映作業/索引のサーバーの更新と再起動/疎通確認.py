"""索引のサーバーの管理の MCP・サーバーのログ・クローンを、読み取りだけで参照できるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402


def server_log() -> None:
    """サーバーのログに稼働中の記録があることを確認する。"""
    if common.last_runtime_record() is None:
        msg = "稼働中の記録の行が無い"
        raise RuntimeError(msg)


failed = False
for label, target, check in (
    ("管理の MCP の status", common.ADMIN_MCP, common.status),
    ("サーバーのログの稼働中の記録", common.LOG_FILE, server_log),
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
