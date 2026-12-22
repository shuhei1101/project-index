# 疎通確認・実行・確認・切り戻しが読み込む共通の関数

REPO=shuhei1101/project-index

# 再試行の値（規約『資源値の決め方』のリトライ・入れ子の待ち）
# 外側の待ち: コマンドの待ちの上限 300 秒。内側の合計の 50% を余裕にするため、内側の合計は 300 / 1.5 = 200 秒以内
# 1 回の打ち切り: GitHub REST API が処理を打ち切る 10 秒（公開仕様）+ 余裕 50% = 15 秒
# 要求の回数: 実行で、読み取り 3 + 書き込み 3 + 再試行の前の再判定 2 = 8 回。15 × 8 = 120 秒
# 再試行の間隔: 2 秒・4 秒にジッター（1 秒未満）を加え、読み取りと書き込みで (3 + 5) × 2 = 16 秒以内
# レートリミットの待ち: 200 - 120 - 16 = 64 秒を合計の上限にする
# 切り戻しは設定ファイルの読み取りが 3 回増えるため、切り戻し.sh で上限を上書きする
ATTEMPTS=3
REQUEST_TIMEOUT=15
RATE_LIMIT_BUDGET=64

# gh api で 1 回だけ要求し、STATUS（HTTP の状態。応答が無ければ空）・HEADERS・BODY を設定する
request() {
  COMMAND="gh api -i $*"
  RC=0
  OUT=$(timeout -s KILL "$REQUEST_TIMEOUT" gh api -i "$@" 2>&1) || RC=$?
  OUT=$(printf '%s\n' "$OUT" | tr -d '\r')
  STATUS=$(printf '%s\n' "$OUT" | sed -n '1s/^HTTP\/[0-9.]* \([0-9][0-9][0-9]\).*/\1/p')
  HEADERS=$(printf '%s\n' "$OUT" | sed '/^$/q')
  BODY=$(printf '%s\n' "$OUT" | sed '1,/^$/d')
  [ "$RC" -eq 0 ]
}

# 1 回の要求で、Pages の配信元（{ブランチ} {フォルダ}）を STATE に設定する。サイトが無ければ「無し」
observe() {
  if request "repos/$REPO/pages" --jq '.source.branch + " " + .source.path'; then
    STATE=$BODY
  elif [ "$STATUS" = 404 ]; then
    STATE=無し
  else
    return 1
  fi
}

header() {
  printf '%s\n' "$HEADERS" | sed -n "s/^$1: *//Ip" | head -n 1
}

backoff() {
  JITTER=$(($(od -An -N2 -tu2 /dev/urandom) % 1000))
  sleep "$(printf '%d.%03d' $((1 << $1)) "$JITTER")"
}

# 失敗した要求を再試行してよければ待って 0 を返し、してはいけなければ REASON を設定して 1 を返す
wait_for_retry() {
  if [ "$1" -ge "$ATTEMPTS" ]; then
    REASON="$ATTEMPTS 回失敗しました"
    return 1
  fi
  case "$STATUS" in
    403 | 429)
      WAIT=$(header retry-after)
      if [ -z "$WAIT" ] && [ "$(header x-ratelimit-remaining)" = 0 ]; then
        WAIT=$(($(header x-ratelimit-reset) - $(date +%s) + 1))
        [ "$WAIT" -ge 1 ] || WAIT=1
      fi
      if [ -z "$WAIT" ]; then
        REASON="再試行の対象でない応答です"
        return 1
      fi
      if [ "$WAIT" -gt "$RATE_LIMIT_BUDGET" ]; then
        REASON="レートリミットの回復の時刻: $(date -d "+$WAIT seconds" '+%Y-%m-%d %H:%M:%S %z')（待ちの上限を超えるため待たない）"
        return 1
      fi
      RATE_LIMIT_BUDGET=$((RATE_LIMIT_BUDGET - WAIT))
      sleep "$WAIT"
      ;;
    5??)
      backoff "$1"
      ;;
    "")
      # 終了コード 4 は gh の未認証
      if [ "$RC" -eq 4 ]; then
        REASON="gh が未認証です"
        return 1
      fi
      backoff "$1"
      ;;
    *)
      REASON="再試行の対象でない応答です"
      return 1
      ;;
  esac
}

# 失敗した要求のコマンドと出力を出して止める
fail_request() {
  echo "$1: failed"
  echo "$COMMAND"
  echo "$REASON（終了コード $RC）"
  echo "$OUT"
  exit 1
}

# 読み取りの関数（第 2 引数）を、再試行しながら実行する。第 1 引数は手順の名前
read_with_retry() {
  N=1
  while ! "$2"; do
    wait_for_retry "$N" || fail_request "$1"
    N=$((N + 1))
  done
}

# 状態を第 2 引数の値にする書き込み（第 3 引数から後ろ）を、再試行しながら実行する。第 1 引数は手順の名前
# 再試行の前に、前の書き込みが適用済みかを observe で再判定する
write_with_retry() {
  LABEL=$1
  DESIRED=$2
  shift 2
  N=1
  while :; do
    if [ "$N" -eq 1 ]; then
      if request "$@"; then return 0; fi
    elif observe; then
      if [ "$STATE" = "$DESIRED" ]; then return 0; fi
      if request "$@"; then return 0; fi
    fi
    wait_for_retry "$N" || fail_request "$LABEL"
    N=$((N + 1))
  done
}

# 管理者の権限（変更に要る）があるかを確認する
read_admin() {
  request "repos/$REPO" --jq .permissions.admin
}

check_admin() {
  read_with_retry "管理者の権限" read_admin
  if [ "$BODY" != "true" ]; then
    echo "管理者の権限（$BODY）: failed"
    echo "$COMMAND"
    exit 1
  fi
  echo "管理者の権限: ok"
}

# 引数が無しか --dry-run だけかを確認する
check_arguments() {
  if [ $# -gt 1 ] || { [ $# -eq 1 ] && [ "$1" != "--dry-run" ]; }; then
    echo "前提確認: failed"
    exit 1
  fi
}
