"""索引のサーバーの再起動の後の、エージェント側の待ち時間を集計する（読み取りのみ）。"""

import sys
from datetime import UTC, datetime, timedelta

sys.dont_write_bytecode = True

import common  # noqa: E402

# 受け付ける引数は、無し（本番）か --dry-run のみ
MAX_ARGV = 2
# マージの前の dry-run で集計する期間
DRY_RUN_HOURS = 3

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    commit = common.shared.retry(common.running_commit)
    included = common.includes_change(commit)
    # 変更前のサーバーは保存先を作成しない
    since = common.started_at() if included else datetime.now(UTC) - timedelta(hours=DRY_RUN_HOURS)
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / ls-tree / 保存先の作成時刻: {error}")
    sys.exit(1)
if not included:
    print("前提確認: failed")
    print(
        f"稼働中の commit {commit} は {common.NEW_FILE} を持たない。先に索引のサーバーを更新して再起動する"
    )
    # マージの前の dry-run では、今のコードの値で集計の動作のみを確認する
    if not dry_run:
        sys.exit(1)
else:
    print("前提確認: ok")

# 計画（--dry-run もここを通る）: 読み取りのみのため、集計まで行う
print(
    f"対象: {since.astimezone():%Y-%m-%d %H:%M} から {common.PERIOD.days * 24} 時間以内の呼び出し"
)
summaries = common.summarize(since)
common.print_summary(summaries)
common.print_loading(summaries, since)
short = common.shortages(summaries)
print(f"件数: {'missing（' + '・'.join(short) + '）' if short else 'ok'}")
print(
    "エージェント側の待ち時間の集計: changed"
    if summaries
    else "エージェント側の待ち時間の集計: skipped"
)
sys.exit(0 if included else 1)
