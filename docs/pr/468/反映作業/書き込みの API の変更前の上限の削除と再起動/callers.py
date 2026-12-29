"""aituber の待ちが、新しい応答の上限より長いかを確認する。"""

from __future__ import annotations

import json
import re
from pathlib import Path

AITUBER = Path("/home/shuhei2441/repo/aituber/.claude/worktrees/develop")
# 書き込みの API の新しい応答の上限の既定値
NEW_RESPONSE_SEC = 70
# aituber の接続の定義が timeout を持たない場合の、Claude Code の要求の待ち時間
CLAUDE_CODE_DEFAULT_MS = 60_000


def _section(text: str, name: str) -> str:
    """設定の YAML から、最上位のキー 1 つの範囲を取得する。"""
    found = re.search(rf"^{name}:[^\n]*\n((?:[ \t]+.*\n?|[ \t]*\n|#.*\n)+)", text, re.MULTILINE)
    return found[1] if found else ""


def _waits(text: str) -> dict[str, float]:
    """`project_index` の範囲の、要求の待ちのキーと秒数を取得する。"""
    rows = re.findall(
        r"^[ \t]+(\w*timeout_sec):[ \t]*([\d.]+)", _section(text, "project_index"), re.M
    )
    return {key: float(value) for key, value in rows if not key.startswith("connect")}


def short_waits(settings: str) -> list[str]:
    """新しい応答の上限以下の、呼び出し側の待ちを並べる（`settings` は適用の後の端末の設定）。"""
    found = re.search(r"^[ \t]+write_api_response_sec:[ \t]*(\d+)", settings, re.MULTILINE)
    limit = int(found[1]) if found else NEW_RESPONSE_SEC
    waits = _waits((AITUBER / "config/defaults.yaml").read_text(encoding="utf-8"))
    user = Path.home() / ".config/aituber/settings.yaml"
    waits |= _waits(user.read_text(encoding="utf-8")) if user.is_file() else {}
    # 書き込みの API の経路のキーが分かれた場合は、名前に write を持つキーを使用する
    written = {key: value for key, value in waits.items() if "write" in key} or waits
    short = [
        f"aituber の project_index.{key}: {value:g} 秒"
        for key, value in written.items()
        if value <= limit
    ]
    if not written:
        short.append("aituber の project_index の待ちのキーが見つからない")
    servers = json.loads((AITUBER / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    aituber = [row for name, row in servers.items() if "aituber" in name]
    if not aituber:
        short.append("aituber の .mcp.json に aituber の接続が見つからない")
    short += [
        f"aituber の .mcp.json の timeout: {row.get('timeout', CLAUDE_CODE_DEFAULT_MS)} ミリ秒"
        for row in aituber
        if row.get("timeout", CLAUDE_CODE_DEFAULT_MS) <= limit * 1000
    ]
    return short
