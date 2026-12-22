"""後続の aituber#576 へ着手できる旨をコメントし、確認:task-planner を付ける。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

# 受け付ける引数は、無し（本番）か --dry-run のみ
MAX_ARGV = 2

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    issue = common.issue()
    commit = common.merged_commit()
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(error)
    sys.exit(1)
if commit is None and not dry_run:
    print("前提確認: failed")
    print(f"{common.SOURCE_REPO}#{common.SOURCE_PR} がマージされていない")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
print(f"マージした commit: {f'ok（{commit}）' if commit else 'missing（マージ前）'}")
if issue["state"] != "OPEN":
    print(f"連絡のコメント: skipped（Issue は {issue['state']}）")
    print("ラベルの付与: skipped")
    sys.exit(0)
text = common.body(commit or "{マージした commit}")
to_comment = not issue["noticed"]
to_label = not issue["labeled"]
if to_comment:
    print("--- 連絡の本文")
    print(text)
    print("---")
if dry_run:
    print(f"連絡のコメント: {'changed' if to_comment else 'skipped（連絡済み）'}")
    print(f"ラベルの付与: {'changed' if to_label else 'skipped'}")
    sys.exit(0)

# 適用: ラベルで受け手が起動するため、コメントを先に投稿する（再実行では、未適用の書き込みのみを行う）
for name, needed, args, sent in (
    (
        "連絡のコメント",
        to_comment,
        ("issue", "comment", common.ISSUE, "-R", common.REPO, "--body-file", "-"),
        text,
    ),
    (
        "ラベルの付与",
        to_label,
        ("issue", "edit", common.ISSUE, "-R", common.REPO, "--add-label", common.LABEL),
        None,
    ),
):
    if not needed:
        print(f"{name}: skipped")
        continue
    try:
        common.gh(*args, text=sent)
    except Exception as error:  # noqa: BLE001
        print(f"{name}: failed")
        print(error)
        sys.exit(1)
    print(f"{name}: changed")
