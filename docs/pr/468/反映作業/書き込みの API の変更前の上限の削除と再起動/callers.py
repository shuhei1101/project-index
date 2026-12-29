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
# aituber が、サーバーに反映した commit を記録する tmux の環境変数
AITUBER_SESSION = "aituber-server"
AITUBER_COMMIT_VARIABLE = "AITUBER_RESTARTED_COMMIT"
AITUBER_WORKSPACES = Path("/home/shuhei2441/.local/share/aituber/workspaces")
DEV_DOCS = Path("/home/shuhei2441/repo/dev-docs/.claude/worktrees/develop")
DEV_DOCS_SETTINGS = Path("/home/shuhei2441/.config/dev-docs/settings.yaml")
DEV_DOCS_PORT = 8781
DEV_DOCS_LOG = Path("/home/shuhei2441/.local/state/dev-docs/logs/dev-docs.log")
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


def _listening_pid(port: int) -> str | None:
    """待ち受けているプロセスの pid（無ければ None）。"""
    found = re.search(r"pid=(\d+)", _run("ss", "-ltnpH", f"sport = :{port}"))
    return found[1] if found else None


def _stamp(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(moment))


def _changed_after(name: str, started: float, files: tuple[Path, ...]) -> list[str]:
    """起動の後に変わった、待ちの値を持つファイルを並べる。"""
    return [
        f"{name} の稼働中のサーバー（起動 {_stamp(started)}）が、{file} の変更"
        f"（{_stamp(file.stat().st_mtime)}）を読み込んでいない"
        for file in files
        if file.is_file() and file.stat().st_mtime > started
    ]


def _stale_aituber() -> list[str]:
    """aituber の稼働中のサーバーに反映されていない、待ちの値を並べる。"""
    pid = _listening_pid(AITUBER_PORT)
    if pid is None:
        return [f"aituber のサーバーが 127.0.0.1:{AITUBER_PORT} で待ち受けていない"]
    recorded = _run(
        "tmux", "show-environment", "-t", f"={AITUBER_SESSION}", AITUBER_COMMIT_VARIABLE
    )
    commit = recorded.strip().partition("=")[2]
    if not commit:
        return ["aituber のサーバーに反映した commit の記録が無い"]
    defaults = "config/defaults.yaml"
    reflected = _run("git", "-C", str(AITUBER), "show", f"{commit}:{defaults}")
    section = _section(reflected, "project_index")
    if section != _section(_read(AITUBER / defaults), "project_index"):
        return [
            f"aituber のサーバーに反映した commit {commit} の {defaults} の待ちが、現在と異なる"
        ]
    # aituber の再起動はプロセスを新規に起動するため、起動の時刻で比べられる
    started = time.time() - int(_run("ps", "-o", "etimes=", "-p", pid))
    return _changed_after("aituber", started, (AITUBER_SETTINGS,))


def _stale_dev_docs() -> list[str]:
    """dev-docs の稼働中のサーバーに反映されていない、待ちの値を並べる。"""
    pid = _listening_pid(DEV_DOCS_PORT)
    if pid is None:
        return [f"dev-docs のサーバーが 127.0.0.1:{DEV_DOCS_PORT} で待ち受けていない"]
    # 自身を置き換えて再起動し、プロセスの起動の時刻が変わらないため、ログの起動の行で確認する
    # ログは容量の上限で入れ替わるため、入れ替わったファイルも検索する
    starts = [
        moment
        for file in DEV_DOCS_LOG.parent.glob(f"{DEV_DOCS_LOG.name}*")
        for moment in re.findall(
            rf"^(\S+ \S+),\d+ .*Started server process \[{pid}\]", _read(file), re.MULTILINE
        )
    ]
    if not starts:
        return [f"{DEV_DOCS_LOG}* に、稼働中のサーバー（pid {pid}）の起動の記録が無い"]
    started = time.mktime(time.strptime(max(starts), "%Y-%m-%d %H:%M:%S"))
    client = DEV_DOCS / "src/dev_docs/integrations/project_index/client.py"
    return _changed_after("dev-docs", started, (client, DEV_DOCS_SETTINGS))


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
    return [*_stale_aituber(), *_stale_dev_docs(), *_old_sessions()]
