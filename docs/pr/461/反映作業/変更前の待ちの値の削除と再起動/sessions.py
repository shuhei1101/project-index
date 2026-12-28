"""プラグインの更新より前に起動した Claude Code のセッションの参照。"""

import json
import subprocess
import time
from pathlib import Path

CACHE = Path("/home/shuhei2441/.claude/plugins/cache/project-index/project-index")


def _updated_at() -> float:
    """待ち時間の値を持つバージョンのプラグインを、初めて導入した時刻を返却する。"""
    times = []
    for file in CACHE.glob("*/.mcp.json"):
        servers = json.loads(file.read_text(encoding="utf-8"))["mcpServers"]
        if "timeout" in servers.get("project-index", {}):
            times.append(file.stat().st_mtime)
    if not times:
        msg = f"{CACHE} に、timeout を持つプラグインが無い"
        raise RuntimeError(msg)
    return min(times)


def old_sessions() -> list[str]:
    """プラグインの更新より前に起動した Claude Code のプロセスを並べる。"""
    updated = _updated_at()
    listed = subprocess.run(
        ["ps", "-eo", "pid=,etimes=,comm="], capture_output=True, text=True, timeout=30, check=True
    ).stdout
    found = []
    for line in listed.splitlines():
        pid, elapsed, name = line.split(None, 2)
        started = time.time() - int(elapsed)
        if name == "claude" and started < updated:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(started))
            found.append(f"  pid {pid}・起動 {stamp}")
    return found
