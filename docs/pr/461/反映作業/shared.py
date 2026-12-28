"""反映作業のスクリプトが共有する、索引のサーバーの状態・クローンとリモートの commit の取得と、待ちの上限・再試行。"""

from __future__ import annotations

import difflib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

# スクリプトを叩くブランチのリポジトリの直下
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))

import restart_check  # noqa: E402

ADMIN_MCP = "http://127.0.0.1:8786/_admin/mcp/"
CLONE = "/home/shuhei2441/repo/project-index/.claude/worktrees/develop"
# 再起動の前の状態の記録（実行が記載し、確認が参照する）
BEFORE_FILE = Path("/tmp/project-index-pr461-before.json")  # noqa: S108
# この作業 PR が追加したファイルとコード（commit がマージした変更を含むかの判定に使用する）
CHANGED_FILE = "src/project_index/shared/timeouts.py"
ADDED_CODE = "class Timeouts(BaseModel)"
# 端末の設定と、書き換える前に取得するバックアップの配置先
SETTINGS = Path("/home/shuhei2441/.config/project-index/settings.yaml")
BACKUP_DIR = Path("/home/shuhei2441/.config/project-index/bk")
BACKUP_PATTERN = re.compile(r"settings\.yaml\.bak-\d{8}-\d{6}-pr461")
# 起動済みのセッションが残る間に使用する、変更前の待ちの値
OLD_WAITS = {"docs_mcp_response_sec": 48, "docs_mcp_write_deadline_sec": 32, "source_load_sec": 22}
# 端末の設定の移し替えと検証に使用する Python（スクリプトを叩くブランチの環境）
PYTHON = ROOT / ".venv" / "bin" / "python"
# 移し替えと検証の 1 回の上限。`migrate --plan` の実測の最大 2.7 秒の 10 倍を切り上げる
SETTINGS_TIMEOUT_SEC = 30
VALIDATE_CODE = (
    "import sys; from pathlib import Path; "
    "from project_index.features.settings.query import load_terminal_config; "
    "from project_index.shared.settings import load_settings; "
    "load_terminal_config(Path(sys.argv[1]), settings=load_settings())"
)
# スクリプトの全体の待ちの上限。起動する側のコマンドの待ちの上限 300 秒から、安全率 20% を引く
TOTAL_SEC = 240
# git の 1 回の上限。最も重い ls-remote の実測の最大 1.83 秒の 10 倍（PR #422 の 3 回計測）を切り上げる
GIT_TIMEOUT_SEC = 20
# tools/list の 1 回の上限。同じサーバーの status の上限（60 秒）に合わせる
TOOLS_LIST_TIMEOUT_SEC = 60
# 1 回目を含む試行の回数と、指数バックオフの基準。status 3 回（60 秒ずつ）と待ち最大 6 秒が全体の上限に収まる
ATTEMPTS = 3
BACKOFF_BASE_SEC = 2
SERVER_ERROR = 500

_deadline = time.monotonic() + TOTAL_SEC


def within(timeout: float) -> float:
    """1 回の待ちの上限を、全体の残り時間に収める。"""
    left = _deadline - time.monotonic()
    if left <= 0:
        msg = f"スクリプトの全体の待ちの上限 {TOTAL_SEC} 秒を超えた"
        raise RuntimeError(msg)
    return min(timeout, left)


def _is_transient(error: Exception) -> bool:
    """接続の失敗・タイムアウト・HTTP 5xx か。"""
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= SERVER_ERROR
    return isinstance(error, (OSError, subprocess.SubprocessError))


def retry[T](action: Callable[[], T]) -> T:
    """読み取りの一時的な失敗を上限つきで再試行する。"""
    for attempt in range(1, ATTEMPTS):
        try:
            return action()
        except Exception as error:
            if not _is_transient(error):
                raise
            time.sleep(within(random.uniform(0, BACKOFF_BASE_SEC * 2 ** (attempt - 1))))  # noqa: S311
    return action()


def _request(method: str, params: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    """管理の MCP のメソッドを 1 回呼び、結果を返却する。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    request = urllib.request.Request(
        ADMIN_MCP,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(request, timeout=within(timeout)) as response:  # noqa: S310
        raw = response.read().decode()
    # 応答がイベントの形式なら、`data:` の行が本文
    lines = [line[6:] for line in raw.splitlines() if line.startswith("data: ")]
    return json.loads(lines[0] if lines else raw)["result"]


def call_tool(name: str, *, timeout: float) -> dict[str, Any]:
    """引数の無い管理の MCP のツールを 1 回呼び、結果を返却する。"""
    return _request("tools/call", {"name": name, "arguments": {}}, timeout=timeout)


def tool_schemas() -> dict[str, dict[str, Any]]:
    """稼働中の管理の MCP のツールの名前 → `inputSchema` を 1 回取得する。"""
    result = _request("tools/list", {}, timeout=TOOLS_LIST_TIMEOUT_SEC)
    return {tool["name"]: tool["inputSchema"] for tool in result["tools"]}


def argument_problems(
    schemas: dict[str, dict[str, Any]], name: str, arguments: dict[str, Any]
) -> list[str]:
    """ツールに指定する引数が、稼働中のサーバーの `inputSchema` に一致しない箇所を返却する。"""
    # import できない環境では、呼び出し側が照合の失敗として扱う
    import jsonschema

    schema = schemas.get(name)
    if schema is None:
        return ["ツールが無い"]
    validator = jsonschema.Draft202012Validator(schema)
    problems = [error.message for error in validator.iter_errors(arguments)]
    # `additionalProperties` の指定が無いスキーマでも、知らない名前の引数を不一致にする
    if "additionalProperties" not in schema:
        known = schema.get("properties", {})
        problems.extend(f"知らない引数: {key}" for key in arguments if key not in known)
    return problems


def status() -> dict[str, Any]:
    """索引のサーバーの状態を 1 回取得する。"""
    return restart_check.fetch_status()


def _git(*args: str) -> str:
    """クローンで git を 1 回実行し、標準出力を返却する。"""
    return subprocess.run(
        ["git", "-C", CLONE, *args],
        capture_output=True,
        text=True,
        timeout=within(GIT_TIMEOUT_SEC),
        check=True,
    ).stdout.strip()


def clone_head() -> str:
    """索引のサーバーが動いているクローンの HEAD を取得する。"""
    return _git("rev-parse", "HEAD")


def remote_head() -> str:
    """リモートの develop の commit を取得する。"""
    return _git("ls-remote", "origin", "refs/heads/develop").split()[0]


def has_change(commit: str) -> bool:
    """commit のコードが、この作業 PR の変更を含むかを返却する。"""
    # この作業 PR が追加したファイルが無い commit は、変更を含まない
    if not _git("ls-tree", "--name-only", commit, "--", CHANGED_FILE):
        return False
    return ADDED_CODE in _git("show", f"{commit}:{CHANGED_FILE}")


def show_diff(before: str, after: str) -> None:
    """端末の設定の差分を、変更した行の前後だけ出力する。"""
    lines = difflib.unified_diff(
        before.splitlines(), after.splitlines(), str(SETTINGS), str(SETTINGS), n=1, lineterm=""
    )
    print("\n".join(lines))


def settings_version(text: str) -> str:
    """端末の設定の本文から、最上位の `version` を取得する。"""
    found = re.search(r"^version:\s*['\"]?(\d+)", text, re.MULTILINE)
    return found[1] if found else ""


def _run_python(text: str, *command: str, variable: bool = False) -> str:
    """端末の設定のコピーに対してスクリプトを叩くブランチのコードを実行し、実行した後の本文を返却する。"""
    with tempfile.TemporaryDirectory() as directory:
        copied = Path(directory) / SETTINGS.name
        copied.write_text(text, encoding="utf-8")
        arguments = list(command) if variable else [*command, str(copied)]
        result = subprocess.run(
            [str(PYTHON), *arguments],
            capture_output=True,
            text=True,
            timeout=within(SETTINGS_TIMEOUT_SEC),
            env={**os.environ, "PROJECT_INDEX_CONFIG": str(copied)},
            check=False,
        )
        if result.returncode != 0:
            msg = f"{PYTHON} {' '.join(arguments)}: {result.stdout}{result.stderr}"
            raise RuntimeError(msg)
        return copied.read_text(encoding="utf-8")


def migrated(text: str) -> str:
    """端末の設定の本文を、`project-index migrate` で version 2 へ移し替えた本文を返却する。"""
    if settings_version(text) != "1":
        return text
    return _run_python(text, "-m", "project_index", "migrate", variable=True)


def validate(text: str) -> None:
    """端末の設定の本文を、サーバーの起動と同じ読み込みで検証する（違反は例外）。"""
    _run_python(text, "-c", VALIDATE_CODE)


def timeout_values(text: str) -> dict[str, str]:
    """`timeouts:` の下の、字下げした 1 行ずつのキーと値を取得する。"""
    found = re.search(r"^timeouts:[ \t]*\n((?:[ \t]+.*\n?)+)", text, re.MULTILINE)
    if found is None:
        return {}
    return dict(re.findall(r"^[ \t]+(\w+):[ \t]*([^\s#]+)", found[1], re.MULTILINE))


def has_old_waits(text: str) -> bool:
    """`timeouts` に、変更前の待ちの値の 3 つのキーが全てあるか。"""
    values = timeout_values(text)
    return all(values.get(key) == str(value) for key, value in OLD_WAITS.items())


def add_old_waits(text: str) -> str:
    """`timeouts` に無い、変更前の待ちの値のキーを追加した本文を返却する。"""
    present = timeout_values(text)
    added = "".join(f"  {key}: {value}\n" for key, value in OLD_WAITS.items() if key not in present)
    if not added:
        return text
    if re.search(r"^timeouts:", text, re.MULTILINE):
        return re.sub(r"^(timeouts:[ \t]*\n)", lambda m: m[1] + added, text, flags=re.MULTILINE)
    # `timeouts` が無い: `clone` の行の次に追加する
    return re.sub(
        r"^(clone:.*\n)", lambda m: f"{m[1]}timeouts:\n{added}", text, count=1, flags=re.MULTILINE
    )


def remove_old_waits(text: str) -> str:
    """変更前の待ちの値の 3 つのキーを削除した本文を返却する（ほかのキーが無ければ `timeouts` も削除する）。"""
    for key, value in OLD_WAITS.items():
        text = re.sub(rf"^[ \t]+{key}:[ \t]*{value}[ \t]*\n", "", text, flags=re.MULTILINE)
    return re.sub(r"^timeouts:[ \t]*\n(?![ \t])", "", text, flags=re.MULTILINE)


def replace_settings(before: str, after: str) -> Path:
    """端末の設定をバックアップしてから、検証済みの本文に置き換える。"""
    # 計画の後にほかの作業が書き換えた: 上書きしない
    if SETTINGS.read_text(encoding="utf-8") != before:
        msg = f"{SETTINGS} が計画の後に書き換えられた"
        raise RuntimeError(msg)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / f"{SETTINGS.name}.bak-{stamp}-pr461"
    backup.write_text(before, encoding="utf-8")
    if backup.read_text(encoding="utf-8") != before:
        msg = f"{backup} の内容が元のファイルと一致しない"
        raise RuntimeError(msg)
    temporary = SETTINGS.with_name(f"{SETTINGS.name}.pr461.tmp")
    temporary.write_text(after, encoding="utf-8")
    temporary.chmod(SETTINGS.stat().st_mode)
    temporary.replace(SETTINGS)
    return backup


def find_backup(matches: Callable[[str], bool]) -> Path | None:
    """自分の作業 PR のバックアップのうち、変更した箇所が変更前の内容を持つ最新のものを選ぶ。"""
    found = [
        path
        for path in sorted(BACKUP_DIR.glob("*"))
        if BACKUP_PATTERN.fullmatch(path.name) and matches(path.read_text(encoding="utf-8"))
    ]
    return found[-1] if found else None


def check_arguments(names: tuple[str, ...], *, tolerated: bool) -> bool:
    """適用で呼ぶ引数の無いツールを稼働中の `inputSchema` と照合し、続けてよいかを返却する。"""
    try:
        schemas = retry(tool_schemas)
        checked = {name: argument_problems(schemas, name, {}) for name in names}
    except Exception as error:  # noqa: BLE001
        print("引数の照合: failed")
        print(f"POST {ADMIN_MCP} tools/list / import jsonschema: {error!r}")
        return False
    for name, problems in checked.items():
        outcome = "ok" if not problems else "missing" if tolerated else "failed"
        print(f"{name} の引数の照合: {outcome}")
        for problem in problems:
            print(f"  {problem}")
    return tolerated or not any(checked.values())


def record_before(current: dict[str, Any]) -> None:
    """再起動の前に配信していた配信元と、除外した行を記録する。"""
    before = restart_check.baseline(current)
    BEFORE_FILE.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"再起動の前の状態の記録: changed（配信中の配信元 {len(before)} 件）")


def call_once(name: str) -> dict[str, Any]:
    """冪等でない管理の MCP のツールを 1 回だけ呼び、構造化した結果を返却する（失敗は例外）。"""
    result = call_tool(name, timeout=TOTAL_SEC)
    outcome: dict[str, Any] = result.get("structuredContent") or {}
    print(f"{name}: {json.dumps(outcome, ensure_ascii=False)}")
    if result.get("isError"):
        msg = f"POST {ADMIN_MCP} {name}: {result.get('content')}"
        raise RuntimeError(msg)
    return outcome


def verify_restarted() -> int:
    """マージした変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻ったことを確認する。"""
    try:
        head = retry(clone_head)
        merged = has_change(head)
    except Exception as error:  # noqa: BLE001
        print("クローンの HEAD: failed")
        print(f"git -C {CLONE} rev-parse HEAD / show: {error}")
        return 1
    print(f"クローンの HEAD: {'ok' if merged else 'failed'}（{head}）")
    if not merged:
        print(f"{CHANGED_FILE} の変更が無い（マージした変更を取り込んでいない）")
        return 1
    with tempfile.TemporaryDirectory() as directory:
        before = BEFORE_FILE
        if not before.is_file():
            print("再起動の前との比較: skipped（記録が無い）")
            before = Path(directory) / "before.json"
            before.write_text("{}", encoding="utf-8")
        code = restart_check.main(["verify", str(before), "--commit", head])
    print(f"再起動の後の配信元の状態: {'ok' if code == 0 else 'failed'}")
    return code


def parse_dry_run() -> bool:
    """受け付ける引数（無しか `--dry-run`）を確認し、`--dry-run` かを返却する。"""
    args = sys.argv[1:]
    if args not in ([], ["--dry-run"]):
        print("前提確認: failed")
        print(f"受け付けない引数: {args}")
        sys.exit(1)
    return bool(args)
