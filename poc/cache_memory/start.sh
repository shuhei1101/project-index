#!/usr/bin/env bash
# PoC のサーバーを起動し、待ち受けと配信元の読み込みを待つ。使い方: start.sh {記録の名前} {ポート}
set -euo pipefail
NAME=$1; PORT=$2; HERE=$(cd "$(dirname "$0")/../.." && pwd); ROOT=${PI_POC_ROOT:-/tmp/pi-poc399}
OUT="$ROOT/out/$NAME"; rm -rf "$OUT" "$ROOT/state-$PORT"; mkdir -p "$OUT" "$ROOT/state-$PORT"
export PROJECT_INDEX_CONFIG="$ROOT/settings.yaml" PROJECT_INDEX_PORT=$PORT PROJECT_INDEX_STATE_DIR="$ROOT/state-$PORT" PI_POC_RSS_CSV="$OUT/rss.csv"
setsid nohup "$HERE/.venv/bin/python" "$HERE/poc/cache_memory/serve.py" > "$OUT/serve.out" 2>&1 &
echo $! > "$OUT/pid"
until curl -sf -m 200 -o /dev/null "http://127.0.0.1:$PORT/sources"; do sleep 1; kill -0 "$(cat "$OUT/pid")"; done
echo "pid=$(cat "$OUT/pid")"
