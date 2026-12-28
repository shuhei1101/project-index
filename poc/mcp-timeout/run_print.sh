#!/usr/bin/env bash
# claude -p で検証用のツールを 1 回呼ぶ。使い方: run_print.sh {作業フォルダ} {No.} {待ちの秒数}
set -u
W=$1; N=$2; S=$3
cd "$W/cwd" || exit 1
# 呼び出し元のセッションの環境変数を引き継がない
exec env -i HOME="$HOME" PATH="$PATH" LANG="${LANG:-C.UTF-8}" TERM=xterm-256color \
  claude-balancer exec --client user --kind short -- bash -c '
    env | cut -d= -f1 | grep -E "^(MCP_|CLAUDE_)" | sort > "$0/env$1"
    exec claude -p "Call the wait_seconds tool exactly once with label=\"no$1\" and seconds=$2. Do not retry. Then report the raw tool result verbatim." \
      --model haiku --setting-sources "" --plugin-dir "$0/p$1" \
      --allowedTools mcp__plugin_poc461_waiter__wait_seconds --output-format stream-json --verbose
  ' "$W" "$N" "$S" < /dev/null
