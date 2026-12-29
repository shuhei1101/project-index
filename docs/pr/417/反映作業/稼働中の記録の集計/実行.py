"""最後の起動の後の稼働中の記録から、通知が届かなかった割合と所要時間を集計して出す（読み取りのみ）。"""

import sys

sys.dont_write_bytecode = True

from common import MIN_COUNT, check_running, print_summary, shortage, summarize  # noqa: E402

MAX_ARGV = 2
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
running_fixed = check_running()
# dry-run は、マージの前でも集計の出力まで確認する
if not running_fixed and not dry_run:
    sys.exit(1)
summary = summarize()
if summary.started_at is None:
    print("前提確認: failed")
    print("最後の起動の行がログに無い")
    sys.exit(1)
print("前提確認: ok")
print_summary(summary)
if summary.count < MIN_COUNT:
    print("件数: failed")
    print(shortage(summary))
    sys.exit(1)
if not running_fixed:
    sys.exit(1)
print("稼働中の記録の集計: ok")
