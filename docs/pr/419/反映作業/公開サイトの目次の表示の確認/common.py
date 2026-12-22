"""公開サイトのビルドと目次のページを読む共通の処理。"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

REPO = "shuhei1101/project-index"
SITE = "https://shuhei1101.github.io/project-index"
PAGES = ("guide", "glossary")


def _gh(path: str) -> dict[str, Any]:
    """GitHub の API を gh で 1 回読み取る。"""
    result = subprocess.run(
        ["gh", "api", path],
        capture_output=True,
        text=True,
        timeout=shared.within(shared.READ_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode != 0:
        msg = f"gh api {path}: {result.stderr.strip()}"
        raise shared.TransientError(msg)
    return json.loads(result.stdout)


def includes_change(commit: str) -> bool:
    """この作業 PR で改名した目次を、commit が全て持つか。"""
    tree = _gh(f"repos/{REPO}/git/trees/{commit}:docs?recursive=1")["tree"]
    paths = {entry["path"] for entry in tree}
    return all(f"{name}/README.mark.md" in paths for name in PAGES)


def latest_build() -> tuple[str, str]:
    """公開サイトの最新のビルドの (状態, commit) を取得する。"""
    build = _gh(f"repos/{REPO}/pages/builds/latest")
    return build["status"], build["commit"]


def page(name: str) -> str:
    """目次のページの本文を取得する（200 でなければ例外になる）。"""
    url = f"{SITE}/{name}/"
    with urllib.request.urlopen(url, timeout=shared.within(shared.READ_TIMEOUT_SEC)) as response:  # noqa: S310
        return response.read().decode()
