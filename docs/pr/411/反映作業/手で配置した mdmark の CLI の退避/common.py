"""mdmark の CLI の配置と、使用される CLI を確認する共通の処理。"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

# 手で配置した CLI（退避の対象）
LAUNCHER = Path("/home/shuhei2441/.local/bin/mdmark")
PACKAGE = Path("/home/shuhei2441/.local/share/mdmark-cli")
TARGETS = (LAUNCHER, PACKAGE)
SETTINGS = Path("/home/shuhei2441/.config/project-index/settings.yaml")
CLONE = Path("/home/shuhei2441/repo/project-index/.claude/worktrees/develop")
TAR_GZ = "https://codeload.github.com/shuhei1101/mdmark/tar.gz"
# `npm prefix -g`・`mdmark --version` の上限。実測の最大 0.49 秒の 10 倍（5 回計測）を切り上げる
CHECK_TIMEOUT_SEC = 5


def run(argv: list[str], timeout: float) -> str:
    """コマンドを 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        argv, capture_output=True, text=True, timeout=shared.within(timeout), check=False
    )
    if result.returncode != 0:
        msg = f"{' '.join(argv)}: 終了コード {result.returncode}\n{result.stderr[-500:]}"
        raise RuntimeError(msg)
    return result.stdout.strip()


def installed_cli() -> Path:
    """`npm install -g` の配置先の mdmark。"""
    return Path(run(["npm", "prefix", "-g"], CHECK_TIMEOUT_SEC)) / "bin" / "mdmark"


def used_cli() -> Path | None:
    """`PATH` で使用される mdmark。"""
    found = shutil.which("mdmark")
    return Path(found) if found else None


def version(path: Path) -> str:
    """CLI の `--version`。"""
    return run([str(path), "--version"], CHECK_TIMEOUT_SEC)


def mdmark_ref() -> str:
    """端末の設定の `mdmark_ref`（無ければ既定の `develop`）。"""
    found = re.search(
        r"^mdmark_ref:\s*[\"']?([^\"'\s#]+)", SETTINGS.read_text(encoding="utf-8"), re.MULTILINE
    )
    return found.group(1) if found else "develop"


def server_is_updated() -> tuple[bool, str]:
    """索引のサーバーが、mdmark の CLI の取得元を修正したコードで動いているか。"""
    running = shared.status()["commit"]
    source = "src/project_index/features/lifecycle/types.py"
    text = run(["git", "-C", str(CLONE), "show", f"{running}:{source}"], CHECK_TIMEOUT_SEC)
    return TAR_GZ in text, running
