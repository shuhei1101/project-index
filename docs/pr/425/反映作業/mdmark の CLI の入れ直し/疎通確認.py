"""管理の MCP・稼働中の commit・mdmark の CLI を、読み取りのみで確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

failed = False
# 稼働中のサーバーが、マージした既定値を含むコードで動いているか
try:
    running = common.shared.retry(common.running_commit)
    print("管理の MCP の status: ok")
    if common.includes_change(running):
        print("稼働中のサーバーのコード: ok")
    else:
        failed = True
        print("稼働中のサーバーのコード: failed")
        print(f"起動した commit {running} が更新前。先に「索引のサーバーの更新と再起動」を実行する")
except Exception as error:  # noqa: BLE001
    failed = True
    print("管理の MCP の status: failed")
    print(f"{common.shared.ADMIN_MCP} / {common.CLONE}: {error}")
# 端末の CLI
try:
    print(f"mdmark の CLI: ok（{common.cli_version()}）")
except Exception as error:  # noqa: BLE001
    failed = True
    print("mdmark の CLI: failed")
    print(error)
sys.exit(1 if failed else 0)
