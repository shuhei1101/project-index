#!/usr/bin/env bash
# 対話モードの claude を起動する（一時のソケットの tmux の中で実行する）。使い方: run_tui.sh {作業フォルダ} {No.}
set -u
W=$1; N=$2
cd "$W/cwd" || exit 1
exec env -i HOME="$HOME" PATH="$PATH" LANG="${LANG:-C.UTF-8}" TERM="${TERM:-xterm-256color}" \
  claude-balancer exec --client user --kind short -- bash -c '
    env | cut -d= -f1 | grep -E "^(MCP_|CLAUDE_)" | sort > "$0/env$1"
    exec claude --model haiku --setting-sources "" --plugin-dir "$0/p$1" \
      --allowedTools mcp__plugin_poc461_waiter__wait_seconds
  ' "$W" "$N"
