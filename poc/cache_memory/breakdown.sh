#!/usr/bin/env bash
# 要求が全て終わるのを待ち、大きさの内訳と、破棄・GC・malloc_trim の後の RSS を記録する。
# 使い方: breakdown.sh {ポート} {記録のフォルダ} [walk]
C="http://127.0.0.1:$(($1 + 1))"; O=$2; : > "$O/breakdown.jsonl"
g() { echo "{\"step\":\"$1\",\"r\":$(curl -s -m 300 "$C/$1")}" >> "$O/breakdown.jsonl"; }
until curl -s "$C/rss" | grep -q '"running": \[0, 0\]'; do kill -0 "$(cat "$O/pid")" || exit 1; sleep 2; done
g rss; g budget; g trim; [ "${3:-}" = walk ] && g walk; g budget
g pymalloc; g gc
if [ "${4:-}" = trimonly ]; then g trim; g rss; exit; fi
g 'drop?kinds=revision'; g 'drop?kinds=file,walks'; g 'drop?kinds=dates'
g 'drop?kinds=schema,sqlite,source_at,resolved,checked,validator'; g gc; g pymalloc; g trim; g rss
