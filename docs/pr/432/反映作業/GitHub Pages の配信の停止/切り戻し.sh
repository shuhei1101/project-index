#!/bin/sh
set -eu

. "$(dirname "$0")/common.sh"

# 要求の回数: 読み取り 3 × 2 + 書き込み 3 + 再試行の前の再判定 2 = 11 回。15 × 11 = 165 秒
# 再試行の間隔: 読み取り 2 種類と書き込みで (3 + 5) × 3 = 24 秒以内
# レートリミットの待ち: 200 - 165 - 24 = 11 秒を合計の上限にする
RATE_LIMIT_BUDGET=11

# develop の docs/_config.yml。無ければ「無し」
read_config() {
  if request "repos/$REPO/contents/docs/_config.yml?ref=develop" --jq .path; then
    CONFIG=$BODY
  elif [ "$STATUS" = 404 ]; then
    CONFIG=無し
  else
    return 1
  fi
}

read_with_retry "Pages のサイトの再作成" observe
if [ "$STATE" = "develop /docs" ]; then
  echo "Pages のサイトの再作成: skipped"
  exit 0
fi
if [ "$STATE" != "無し" ]; then
  echo "Pages のサイトの再作成: failed"
  echo "実行の後に別の配信元（$STATE）が設定されているため、再作成しません"
  exit 1
fi
# 除外の設定が無い docs/ をビルドすると、内部の文書が公開サイトに出るため、設定ファイルがある場合のみ再作成する
read_with_retry "公開サイトの設定ファイル" read_config
if [ "$CONFIG" = "無し" ]; then
  echo "公開サイトの設定ファイル: failed"
  echo "$COMMAND"
  echo "develop に docs/_config.yml がありません。公開サイトのファイルを削除した変更を、先に develop で取り消してください"
  exit 1
fi
echo "公開サイトの設定ファイル: ok"
write_with_retry "Pages のサイトの再作成" "develop /docs" \
  -X POST "repos/$REPO/pages" -f build_type=legacy -f 'source[branch]=develop' -f 'source[path]=/docs'
echo "Pages のサイトの再作成: changed"
