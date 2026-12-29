"""呼び出し側（aituber・dev-docs）の待ちが、稼働中のプロセスで、新しい応答の上限より長いかを確認する。"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

AITUBER = Path("/home/shuhei2441/repo/aituber/.claude/worktrees/develop")
AITUBER_SETTINGS = Path("/home/shuhei2441/.config/aituber/settings.yaml")
AITUBER_PORT = 8785
AITUBER_WORKSPACES = Path("/home/shuhei2441/.local/share/aituber/workspaces")
DEV_DOCS = Path("/home/shuhei2441/repo/dev-docs/.claude/worktrees/develop")
DEV_DOCS_SETTINGS = Path("/home/shuhei2441/.config/dev-docs/settings.yaml")
DEV_DOCS_PORT = 8781
# 書き込みの API の新しい応答の上限の既定値
NEW_RESPONSE_SEC = 70
# 接続の定義が timeout を持たない場合の、Claude Code の要求の待ち時間
CLAUDE_CODE_DEFAULT_MS = 60_000
COMMAND_TIMEOUT_SEC = 30


def _read(path: Path) -> str:
    """ファイルの内容（無ければ空）。"""
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _section(text: str, name: str) -> str:
    """YAML から、キー 1 つの下の、字下げが深い範囲を取得する。"""
    found = re.search(
        rf"^([ \t]*){name}:[ \t]*(?:#.*)?\n((?:\1[ \t]+.*\n?|[ \t]*\n)+)", text, re.MULTILINE
    )
    return found[2] if found else ""


def _seconds(text: str, pattern: str) -> dict[str, float]:
    """範囲の中の、名前がパターンに一致するキーと秒数を取得する。"""
    rows = re.findall(rf"^[ \t]+({pattern}):[ \t]*([\d.]+)", text, re.MULTILINE)
    return {key: float(value) for key, value in rows}


def _short_aituber(limit: int) -> list[str]:
    """応答の上限以下の、aituber の書き込みの API の待ちを並べる。"""
    waits: dict[str, float] = {}
    for file in (AITUBER / "config/defaults.yaml", AITUBER_SETTINGS):
        waits |= _seconds(_section(_read(file), "project_index"), r"\w*timeout_sec")
    waits = {key: value for key, value in waits.items() if not key.startswith("connect")}
    # 書き込みの API の経路のキーが分かれた場合は、名前に write を持つキーを使用する
    waits = {key: value for key, value in waits.items() if "write" in key} or waits
    if not waits:
        return ["aituber の project_index の待ちのキーが見つからない"]
    return [
        f"aituber の project_index.{key}: {value:g} 秒"
        for key, value in waits.items()
        if value <= limit
    ]


def _short_connection(limit: int) -> list[str]:
    """応答の上限以下の、aituber の MCP への Claude Code の待ちを並べる。"""
    servers = json.loads(_read(AITUBER / ".mcp.json"))["mcpServers"]
    rows = {name: row for name, row in servers.items() if "aituber" in name}
    short = [
        f"aituber の .mcp.json の {name} の timeout: {wait} ミリ秒"
        for name, row in rows.items()
        if (wait := row.get("timeout", CLAUDE_CODE_DEFAULT_MS)) <= limit * 1000
    ]
    # 制作のワークスペースに指定する接続の定義は、値を組み立てるコードのため timeout の有無のみを参照する
    code = _read(AITUBER / "src/aituber/features/production/workspace.py")
    found = re.search(r"def _mcp_config\(.*?(?=\n    (?:async )?def |\Z)", code, re.DOTALL)
    if found is None or '"timeout"' not in found[0]:
        short.append("aituber の workspace.py の _mcp_config に timeout が無い")
    return short if rows else [*short, "aituber の .mcp.json に aituber の接続が見つからない"]


def _short_dev_docs(limit: int) -> list[str]:
    """応答の上限以下の、dev-docs の書き込みの API の待ちを並べる。"""
    section = _section(_section(_read(DEV_DOCS_SETTINGS), "timeouts"), "project_index")
    code = _read(DEV_DOCS / "src/dev_docs/integrations/project_index/client.py")
    default = re.search(r"^PROJECT_INDEX_WRITE_TIMEOUT_SEC = ([\d.]+)", code, re.MULTILINE)
    # 端末の設定の値が、既定値より優先される
    waits = _seconds(section, "write_sec") or ({"write_sec": float(default[1])} if default else {})
    if not waits:
        return ["dev-docs の書き込みの API の待ちが見つからない"]
    return [
        f"dev-docs の timeouts.project_index.{key}: {value:g} 秒"
        for key, value in waits.items()
        if value <= limit
    ]


def _run(*command: str) -> str:
    return subprocess.run(
        command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SEC, check=True
    ).stdout


def _started(pid: str) -> float:
    """プロセスの起動の時刻。"""
    return time.time() - int(_run("ps", "-o", "etimes=", "-p", pid))


def _stamp(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(moment))


def _not_restarted(name: str, port: int, files: tuple[Path, ...]) -> list[str]:
    """待ちの値を持つファイルが、待ち受けているプロセスの起動の後に変わっていれば並べる。"""
    listening = re.search(r"pid=(\d+)", _run("ss", "-ltnpH", f"sport = :{port}"))
    if listening is None:
        return [f"{name} のプロセスが 127.0.0.1:{port} で待ち受けていない"]
    started = _started(listening[1])
    return [
        f"{name} の稼働中のプロセス（起動 {_stamp(started)}）が、{file} の変更"
        f"（{_stamp(file.stat().st_mtime)}）を読み込んでいない"
        for file in files
        if file.is_file() and file.stat().st_mtime > started
    ]


def _old_sessions() -> list[str]:
    """aituber の接続の定義の変更より前に起動した、aituber の Claude Code のセッションを並べる。"""
    files = (AITUBER / ".mcp.json", AITUBER / "src/aituber/features/production/workspace.py")
    updated = max(file.stat().st_mtime for file in files)
    found = []
    for line in _run("ps", "-eo", "pid=,etimes=,comm=").splitlines():
        pid, elapsed, name = line.split(None, 2)
        if name != "claude" or time.time() - int(elapsed) >= updated:
            continue
        try:
            folder = Path(f"/proc/{pid}/cwd").readlink()
        except OSError:
            # 一覧の取得の後に終了したプロセス
            continue
        if folder.is_relative_to(AITUBER.parents[2]) or folder.is_relative_to(AITUBER_WORKSPACES):
            found.append(
                f"aituber の接続の定義の変更より前に起動したセッション: pid {pid}・{folder}"
            )
    return found


def short_waits(settings: str) -> list[str]:
    """新しい上限を有効にできない理由を並べる（`settings` は適用の後の project-index の端末の設定）。"""
    found = _seconds(_section(settings, "timeouts"), "write_api_response_sec")
    limit = int(found.get("write_api_response_sec", NEW_RESPONSE_SEC))
    short = [*_short_aituber(limit), *_short_connection(limit), *_short_dev_docs(limit)]
    # 値が足りない間は、値を変更した後の再起動を確認しない
    if short:
        return short
    return [
        *_not_restarted(
            "aituber", AITUBER_PORT, (AITUBER / "config/defaults.yaml", AITUBER_SETTINGS)
        ),
        *_not_restarted(
            "dev-docs",
            DEV_DOCS_PORT,
            (DEV_DOCS / "src/dev_docs/integrations/project_index/client.py", DEV_DOCS_SETTINGS),
        ),
        *_old_sessions(),
    ]
