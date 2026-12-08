"""フックが接続先のポートと端末の設定のパスを決める規則と既定値（サーバーの端末の設定と同じ規則）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

PORT_ENV = "PROJECT_INDEX_PORT"
CONFIG_ENV = "PROJECT_INDEX_CONFIG"
XDG_CONFIG_HOME_ENV = "XDG_CONFIG_HOME"
DEFAULT_PORT = 8786
# `XDG_CONFIG_HOME` が無いか空の文字列か相対パスのときの設定の置き場の親
DEFAULT_CONFIG_HOME = "~/.config"
CONFIG_FILE = "project-index/settings.yaml"


def config_path(env: Mapping[str, str]) -> Path:
    """サーバーと同じ規則で端末の設定のパスを決める。"""
    value = env.get(CONFIG_ENV)
    if value:
        return Path(value).expanduser()
    home = env.get(XDG_CONFIG_HOME_ENV) or ""
    base = Path(home) if os.path.isabs(home) else Path(DEFAULT_CONFIG_HOME).expanduser()
    return base / CONFIG_FILE


def top_level_value(config: Path, key: str) -> str | None:
    """端末の設定のトップレベルの `{key}:` の行の値だけを読み込む（標準ライブラリに YAML が無いため）。"""
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return None
    prefix = f"{key}:"
    for line in text.splitlines():
        # 行頭が `{key}:` の最初の行だけを見る（字下げした行は別のキー）
        if line.startswith(prefix):
            value = line[len(prefix) :].split("#", 1)[0].strip().strip("\"'")
            return value or None
    return None


def connect_port(env: Mapping[str, str]) -> int:
    """`PROJECT_INDEX_PORT` → 端末の設定の `port` → `DEFAULT_PORT` の順で接続先のポートを決める。"""
    for value in (env.get(PORT_ENV), top_level_value(config_path(env), "port")):
        if value is None:
            continue
        try:
            return int(value)
        except ValueError:
            continue
    return DEFAULT_PORT
