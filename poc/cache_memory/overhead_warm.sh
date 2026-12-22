#!/usr/bin/env bash
# 4 つの構成のサーバーを起動したまま、保持済みの読み取りを交互に繰り返し、CPU 時間の中央値を比べる。使い方: overhead_warm.sh {回数}
H=$(cd "$(dirname "$0")" && pwd); PY="$H/../../.venv/bin/python"; O=/tmp/pi-poc399/out
unset PYTHONMALLOC PI_POC_CACHE_MB PI_POC_SHARE PI_POC_FEEDBACK
declare -A PORT=([a1]=8896 [a2]=8906 [b]=8926)
cpu() { awk '{print $14+$15}' "/proc/$(cat "$O/$1/pid")/stat"; }
load() { "$PY" "$H/load.py" --port "${PORT[$1]}" --scope small --rounds "$2" --clients 4 --min-available 3200 --out "$O/$1/warm.jsonl" --duration 300 >/dev/null; }
bash "$H/start.sh" a1 8896 & bash "$H/start.sh" a2 8906 & wait
PI_POC_CACHE_MB=2048 PI_POC_SHARE=1 PI_POC_FEEDBACK=1 bash "$H/start.sh" b 8926 & wait
for n in a1 a2 b; do load $n 2; done
for n in a1 a2 b; do until curl -s "http://127.0.0.1:$((PORT[$n]+1))/rss" | grep -q '"running": \[0, 0\]'; do sleep 1; done; done; sleep 10
: > /tmp/pi-poc399/warm.csv
for i in $(seq "$1"); do for n in a1 b a2; do c=$(cpu $n); s=$(date +%s%N); load $n 4; echo "$n,$(( $(cpu $n) - c )),$(( ($(date +%s%N) - s) / 1000000 ))" >> /tmp/pi-poc399/warm.csv; done; done
for n in a1 a2 b; do tail -1 "$O/$n/rss.csv"; kill "$(cat "$O/$n/pid")"; done
"$PY" - <<'P'
import collections,statistics as st
d=collections.defaultdict(list)
for l in open("/tmp/pi-poc399/warm.csv"):
    n,c,w=l.split(","); d[n].append((int(c)*10,int(w)))
for n,v in d.items(): print(n,"回数",len(v),"CPU ms 中央値",st.median(x[0] for x in v),"所要時間 ms 中央値",st.median(x[1] for x in v),"CPU の範囲",min(x[0] for x in v),max(x[0] for x in v))
P
