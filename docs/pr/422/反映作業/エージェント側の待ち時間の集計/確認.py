"""再起動の後の待ち時間が目標値以下で、WorktreeLoadingError が無いことを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

try:
    commit = common.shared.retry(common.running_commit)
    if not common.includes_change(commit):
        print("稼働中のコード: failed")
        print(f"稼働中の commit {commit} は {common.NEW_FILE} を持たない")
        sys.exit(1)
    since = common.started_at()
    summaries = common.summarize(since)
except Exception as error:  # noqa: BLE001
    print("待ち時間の集計: failed")
    print(error)
    sys.exit(1)
common.print_summary(summaries)
common.print_loading(summaries, since)
problems = [
    *(f"件数が足りない: {item}" for item in common.shortages(summaries)),
    *common.violations(summaries, since),
]
print("待ち時間: ok" if not problems else "待ち時間: failed")
for problem in problems:
    print(problem)
sys.exit(1 if problems else 0)
