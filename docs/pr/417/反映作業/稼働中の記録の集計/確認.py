"""通知が届かなかった割合が、非機能要件の決定値以下であることを確認する。"""

import sys

sys.dont_write_bytecode = True

from common import LIMIT_PERCENT, MIN_COUNT, check_running, print_summary, shortage, summarize  # noqa: E402

if not check_running():
    sys.exit(1)
summary = summarize()
print_summary(summary)
if summary.count < MIN_COUNT:
    print("件数: failed")
    print(shortage(summary))
    sys.exit(1)
if summary.missed_percent > LIMIT_PERCENT:
    print("通知が届かなかった割合: failed")
    sys.exit(1)
print("通知が届かなかった割合: ok")
