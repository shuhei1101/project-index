"""稼働中の索引のサーバーの管理の MCP と、クローンの上流へ読み取りのみでつながるかを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import ADMIN_MCP, CLONE, git, read_status  # noqa: E402

failed = False
try:
    read_status()
    print("管理の MCP: ok")
except Exception as error:  # noqa: BLE001
    print("管理の MCP: failed")
    print(f"POST {ADMIN_MCP} status: {error}")
    failed = True
try:
    git("ls-remote", "--exit-code", "origin", "refs/heads/develop")
    print("クローンの上流: ok")
except Exception as error:  # noqa: BLE001
    print("クローンの上流: failed")
    print(f"git -C {CLONE} ls-remote origin refs/heads/develop: {error}")
    failed = True
sys.exit(1 if failed else 0)
