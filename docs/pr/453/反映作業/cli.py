"""端末の mdmark の CLI のバージョンの取得と、codeload の tar.gz からの導入。"""

from __future__ import annotations

import shutil
import subprocess

import shared

# 切り戻しで再導入するバージョン（この作業 PR の前の既定の参照）
PREVIOUS_VERSION = "v0.17.1"
PACKAGE = "https://codeload.github.com/shuhei1101/mdmark/tar.gz"
# `mdmark --version` の上限。実測の最大 0.49 秒の 10 倍（PR #425 の 5 回計測）を切り上げる
VERSION_TIMEOUT_SEC = 5


def _run(argv: list[str], *, timeout: float) -> str:
    """コマンドを 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        argv, capture_output=True, text=True, timeout=shared.within(timeout), check=False
    )
    if result.returncode != 0:
        msg = f"{' '.join(argv)}: 終了コード {result.returncode}\n{result.stderr[-500:]}"
        raise RuntimeError(msg)
    return result.stdout.strip()


def version() -> str:
    """`PATH` で使用される mdmark の CLI の `--version` の出力を返却する。"""
    path = shutil.which("mdmark")
    if path is None:
        msg = "PATH に mdmark がありません"
        raise RuntimeError(msg)
    return _run([path, "--version"], timeout=VERSION_TIMEOUT_SEC)


def install(ref: str) -> None:
    """指定のタグの CLI を npm グローバル配置先へ再導入する。"""
    _run(["npm", "install", "-g", f"{PACKAGE}/{ref}"], timeout=shared.TOTAL_SEC)
