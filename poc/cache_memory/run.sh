#!/usr/bin/env bash
# 起動・負荷・内訳の記録・停止を続けて行う。使い方: run.sh {名前} {ポート} {RSS の上限 MB} {walk か -} [load.py の追加の引数...]
N=$1 P=$2 R=$3 W=$4; shift 4; H=$(cd "$(dirname "$0")" && pwd); O=/tmp/pi-poc399/out/$N
bash "$H/start.sh" "$N" "$P" && sleep 12 && curl -s "localhost:$((P+1))/gc" > "$O/start.json"
timeout -k 30 2400 "$H/../../.venv/bin/python" "$H/load.py" --port "$P" --out "$O/load.jsonl" --max-rss "$R" "$@" > "$O/load.out" 2>&1
bash "$H/breakdown.sh" "$P" "$O" "$W"; kill "$(cat "$O/pid")"; echo "finished $N"
