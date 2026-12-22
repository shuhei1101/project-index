#!/usr/bin/env bash
# 本番の端末の設定の配信元を複製し、PoC のサーバー用の端末の設定とワークツリーと commit の一覧を作る。
# 本番のクローン・ワークツリーには書き込まない。
set -euo pipefail
SRC=/home/shuhei2441/repo
ROOT=${PI_POC_ROOT:-/tmp/pi-poc399}
mkdir -p "$ROOT/repo" "$ROOT/out" "$ROOT/tmp"
: > "$ROOT/worktrees.txt"; : > "$ROOT/commits.txt"
declare -A WT=([ai-monitor]=10 [aituber]=10 [knowledge]=10 [mindstella]=10)
one() {
  local r=$1 dst="$ROOT/repo/$1"
  if [ ! -d "$dst/.git" ]; then
    git clone -q --local --no-checkout "$SRC/$r" "$dst"
    # 複製の元のリモート追跡ブランチの先頭を develop にする
    git -C "$dst" fetch -q origin refs/remotes/origin/develop:refs/poc/develop
    git -C "$dst" worktree add -q -B develop "$dst/.claude/worktrees/develop" refs/poc/develop
  fi
  for i in $(seq 1 "${WT[$r]:-0}"); do
    local wt="$dst/.claude/worktrees/poc-wt-$i"
    [ -d "$wt" ] || git -C "$dst" worktree add -q --detach "$wt" "refs/poc/develop~$((i * 2))"
    echo "$r $wt" >> "$ROOT/tmp/wt.$r"
  done
  git -C "$dst" log --first-parent --format=%H -30 refs/poc/develop | sed "s/^/$r /" >> "$ROOT/tmp/co.$r"
}
rm -f "$ROOT"/tmp/{wt,co}.*
REPOS=$(ls -d "$SRC"/{ai-monitor,aituber,knowledge,mindstella,dev-docs,mdmark,voice-paste,gui-support,observability,claude-balancer,rule-inject,alias-inject,shuhdev-gateway,project-index} | xargs -n1 basename)
for r in $REPOS; do one "$r" & done; wait
cat "$ROOT"/tmp/wt.* > "$ROOT/worktrees.txt"; cat "$ROOT"/tmp/co.* > "$ROOT/commits.txt"
wc -l "$ROOT/worktrees.txt" "$ROOT/commits.txt"
