"""プラグイン project-index の導入先と、待ち時間の値の参照。"""

import json
from pathlib import Path

PLUGIN = "project-index@project-index"
INSTALLED = Path("/home/shuhei2441/.claude/plugins/installed_plugins.json")
# マージした変更が持つ、接続側とフックの待ち時間
MCP_TIMEOUTS = {"project-index": 120000, "project-index-admin": 300000}
HOOK_TIMEOUTS = {"SessionStart": 40, "PreToolUse": 10, "PostToolUse": 30}


def installs() -> list[dict[str, str]]:
    """導入先（スコープと配置先）の並びを返却する。"""
    return json.loads(INSTALLED.read_text(encoding="utf-8"))["plugins"].get(PLUGIN, [])


def problems(install: dict[str, str]) -> list[str]:
    """導入先の待ち時間の値のうち、マージした変更と違うものを並べる。"""
    root = Path(install["installPath"])
    servers = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    hooks = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    values = {
        f".mcp.json {name}": (servers[name].get("timeout"), v) for name, v in MCP_TIMEOUTS.items()
    }
    values |= {
        f"hooks.json {name}": (hooks[name][0]["hooks"][0].get("timeout"), v)
        for name, v in HOOK_TIMEOUTS.items()
    }
    return [
        f"{key} の timeout が {now}（{want} ではない）"
        for key, (now, want) in values.items()
        if now != want
    ]


def label(install: dict[str, str]) -> str:
    """導入先の表示名を作る。"""
    return f"{install['scope']}・{install['version']}・{install['installPath']}"
