"""稼働中の索引のサーバーが、develop の worktree の HEAD の、修正を含む commit で動いていることを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import ADMIN_MCP, CLONE, git, has_fix, read_status  # noqa: E402

try:
    running = str(read_status()["commit"])
    head = git("rev-parse", "HEAD")
    fixed = has_fix(running)
except Exception as error:  # noqa: BLE001
    print("稼働中の commit: failed")
    print(f"POST {ADMIN_MCP} status / git -C {CLONE}: {error}")
    sys.exit(1)
if running == head and fixed:
    print(f"稼働中の commit: ok（{running}）")
    sys.exit(0)
print("稼働中の commit: failed")
print(f"稼働中: {running}（修正を{'含む' if fixed else '含まない'}）・クローンの HEAD: {head}")
sys.exit(1)
