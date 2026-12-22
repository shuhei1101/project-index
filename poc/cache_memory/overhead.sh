#!/usr/bin/env bash
# 上限に達しない同じ要求を処理するサーバーの CPU 時間と所要時間を、変更なし（a）と試作（b）で交互に比べる。
# 使い方: overhead.sh {ポート} {記録} {並び。例 "a b a b"}
H=$(cd "$(dirname "$0")" && pwd); PY="$H/../../.venv/bin/python"; O=/tmp/pi-poc399/out; P=$1
unset PYTHONMALLOC PI_POC_CACHE_MB PI_POC_SHARE PI_POC_FEEDBACK
cpu() { awk '{print ($14+$15)/100}' "/proc/$(cat "$O/$N/pid")/stat"; }
i=0
for v in $3; do
  i=$((i+1)); N="$2-$i-$v"
  case $v in
    a) bash "$H/start.sh" "$N" "$P" >/dev/null;;
    m) PYTHONMALLOC=malloc bash "$H/start.sh" "$N" "$P" >/dev/null;;
    b) PYTHONMALLOC=malloc PI_POC_CACHE_MB=2048 PI_POC_SHARE=1 PI_POC_FEEDBACK=1 bash "$H/start.sh" "$N" "$P" >/dev/null;;
  esac
  # 起動の裏の検査と書き出しが終わるのを待つ
  prev=-1; while c=$(cpu); [ "$(echo "$c - $prev > 0.3" | bc)" = 1 ]; do prev=$c; sleep 3; done
  c0=$(cpu); "$PY" "$H/load.py" --port "$P" --scope small --rounds 1 --clients 4 --min-available 3500 --out "$O/$N/cold.jsonl" --duration 300 > "$O/$N/cold.out"
  c1=$(cpu); "$PY" "$H/load.py" --port "$P" --scope small --rounds 6 --clients 4 --min-available 3500 --out "$O/$N/warm.jsonl" --duration 300 > "$O/$N/warm.out"
  c2=$(cpu); echo "$v start_cpu=$c0 cold_cpu=$(echo "$c1-$c0"|bc) warm_cpu=$(echo "$c2-$c1"|bc) cold=$(tail -1 "$O/$N/cold.out") warm=$(tail -1 "$O/$N/warm.out") rss=$(tail -1 "$O/$N/rss.csv") load=$(cut -d' ' -f1 /proc/loadavg)"
  kill "$(cat "$O/$N/pid")"; sleep 1
done
