#!/usr/bin/env bash
# 複製した ai-monitor に、実際の作業ブランチと過去の develop の commit からワークツリーを 30 個まで作る
set -euo pipefail
cd /tmp/poc-413/repo/ai-monitor
has() { git cat-file -e "$1:project-index.yaml" 2>/dev/null; }
count() { ls -d .claude/worktrees/*/project-index.yaml 2>/dev/null | wc -l; }
for b in $(git -C ~/repo/ai-monitor worktree list --porcelain | sed -n 's#^branch refs/heads/##p'); do
  d=.claude/worktrees/${b//\//-}; [ -e "$d" ] && continue
  [ "$(count)" -ge 30 ] && break
  if git rev-parse -q --verify "$b" >/dev/null && has "$b"; then git worktree add -f -q "$d" "$b"; fi
done
for c in $(git log --first-parent --format=%h develop | awk 'NR%3==0' | sed -n 1,200p); do
  [ "$(count)" -ge 30 ] && break
  [ -e ".claude/worktrees/old-$c" ] && continue
  if has "$c"; then git worktree add -f -q --detach ".claude/worktrees/old-$c" "$c"; fi
done
count
