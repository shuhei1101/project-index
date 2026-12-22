#!/bin/sh
set -eu

. "$(dirname "$0")/common.sh"

# 前提確認
check_arguments "$@"
read_with_retry "前提確認" observe
# 切り戻しが再作成する配信元と同じ設定のときのみ削除する
if [ "$STATE" != "無し" ] && [ "$STATE" != "develop /docs" ]; then
  echo "前提確認: failed"
  echo "Pages の配信元（$STATE）が develop の /docs ではありません"
  exit 1
fi
echo "前提確認: ok"

# 計画（--dry-run もここを通る）
if [ "$STATE" = "無し" ]; then
  echo "Pages のサイトの削除: skipped"
  exit 0
fi
echo "--- repos/$REPO/pages"
echo "-$STATE"
echo "+無し"
if [ "${1:-}" = "--dry-run" ]; then
  echo "Pages のサイトの削除: changed"
  exit 0
fi

# 適用
write_with_retry "Pages のサイトの削除" "無し" -X DELETE "repos/$REPO/pages"
echo "Pages のサイトの削除: changed"
