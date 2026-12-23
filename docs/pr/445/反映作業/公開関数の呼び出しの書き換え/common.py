"""公開関数の呼び出しの書き換えの各スクリプトが使用する対象と検索。"""

import re
import subprocess
from pathlib import Path
from typing import cast

# 引数がオブジェクト 1 つに変わった公開関数
FUNCTIONS = (
    "mount",
    "mountView",
    "mountComments",
    "render",
    "renderForMount",
    "setPartModuleLoader",
    "toPureMarkdown",
)
# 呼び出しを探すファイルの拡張子
EXTENSIONS = {
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".vue",
    ".svelte",
    ".md",
    ".py",
    ".yaml",
    ".yml",
}
# 探す対象から除外するパスの先頭（経緯の記録・ビルドの生成物）
EXCLUDED_PREFIXES = ("docs/pr/", ".bk/", "bk/", "dist/", "node_modules/")
# 読み込むファイルの大きさの上限（バイト）。これより大きいファイルは生成物として扱う
MAX_FILE_BYTES = 2_000_000
# git の 1 回の打ち切り（秒）
GIT_TIMEOUT_SECONDS = 30
GIT = "git"
# 時間切れを表す終了コード（coreutils の timeout と同じ値）
TIMEOUT_RETURNCODE = 124

# mdmark のモジュールからの名前付きの import（静的な import と、動的な import の分割代入）
IMPORT = re.compile(
    r"(?:import\s*\{([^}]*)\}\s*from\s*['\"][^'\"]*mdmark[^'\"]*['\"])"
    r"|(?:\{([^}]*)\}\s*=\s*(?:await\s+)?import\(\s*['\"][^'\"]*mdmark[^'\"]*['\"]\s*\))",
    re.S,
)
# mdmark の名前空間からの呼び出し（`mdmark.mount(` など）
NAMESPACED = re.compile(rf"\b\w*mdmark\w*\.(?:{'|'.join(FUNCTIONS)})\s*\(\s*(?![{{)])", re.I)


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    """コマンドを実行して結果を返却する。時間切れは終了コード `TIMEOUT_RETURNCODE` の失敗にする。"""
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as error:
        return subprocess.CompletedProcess(command, TIMEOUT_RETURNCODE, "", str(error))


def failure_detail(result: subprocess.CompletedProcess[str]) -> str:
    """失敗したコマンドと stderr を、出力に載せる文字列で返却する。"""
    command = cast("list[str]", result.args)
    return f"{' '.join(command)}\n{result.stderr}"


def target_root(argv: list[str]) -> tuple[Path, bool]:
    """引数から対象のリポジトリの場所と --dry-run の有無を返却する。"""
    args = list(argv)
    dry_run = bool(args) and args[-1] == "--dry-run"
    if dry_run:
        _ = args.pop()
    if len(args) > 1 or any(a.startswith("-") for a in args):
        message = f"受け付けない引数: {argv}"
        raise ValueError(message)
    root = Path(args[0] if args else ".").resolve()
    probe = run([GIT, "-C", str(root), "rev-parse", "--show-toplevel"])
    if probe.returncode != 0:
        message = f"リポジトリを確認できません: {root}\n{failure_detail(probe)}"
        raise ValueError(message)
    if Path(probe.stdout.strip()).resolve() != root:
        message = f"リポジトリの直下ではありません: {root}"
        raise ValueError(message)
    return root, dry_run


def imported_names(text: str) -> set[str]:
    """mdmark のモジュールから import した公開関数の、ファイルの中の名前を返却する。"""
    names: set[str] = set()
    for match in IMPORT.finditer(text):
        for item in (match.group(1) or match.group(2) or "").split(","):
            # `mount as mdmarkMount`・`mount: mdmarkMount` の別名を取る
            parts = re.split(r"\s+as\s+|\s*:\s*", item.strip())
            if parts[0] in FUNCTIONS:
                names.add(parts[-1])
    return names


def positional_calls(root: Path) -> list[str]:
    """公開関数を位置引数で呼んでいる行を `{パス}:{行}: {本文}` で返却する。

    対象のファイルの一覧を取得できなければ `RuntimeError`。
    """
    listing = run([GIT, "-C", str(root), "ls-files", "-z"])
    if listing.returncode != 0:
        message = f"Git が追跡しているファイルを取得できません: {root}\n{failure_detail(listing)}"
        raise RuntimeError(message)
    found: list[str] = []
    for name in listing.stdout.split("\0"):
        path = root / name
        if (
            not name
            or name.startswith(EXCLUDED_PREFIXES)
            or path.suffix not in EXTENSIONS
            or not path.is_file()
            or path.stat().st_size > MAX_FILE_BYTES
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        local = imported_names(text)
        # 第 1 引数が `{` でも `)` でもない呼び出しを位置引数の呼び出しとする
        direct = (
            re.compile(rf"(?<![\w.$])(?:{'|'.join(map(re.escape, local))})\s*\(\s*(?![{{)])")
            if local
            else None
        )
        for no, line in enumerate(text.splitlines(), 1):
            if NAMESPACED.search(line) or (direct and direct.search(line)):
                found.append(f"{name}:{no}: {line.strip()}")
    return found
