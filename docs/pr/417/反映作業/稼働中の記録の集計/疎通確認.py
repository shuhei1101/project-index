"""索引のサーバーのログを参照でき、最後の起動の行と `post_write` の行があるかを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import LOG_DIR, check_running, summarize  # noqa: E402

if not check_running():
    sys.exit(1)
try:
    summary = summarize()
except Exception as error:  # noqa: BLE001
    print("稼働中の記録: failed")
    print(f"{LOG_DIR}: {error}")
    sys.exit(1)
if summary.started_at is None or not summary.count:
    print("稼働中の記録: failed")
    print(f"{LOG_DIR}: 起動の行 {summary.started_at}・post_write の行 {summary.count} 件")
    sys.exit(1)
print("稼働中の記録: ok")
