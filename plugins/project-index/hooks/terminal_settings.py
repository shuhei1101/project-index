"""フックが接続先のポートと端末の設定のパスを決める規則と既定値（サーバーの端末の設定と同じ規則）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

PORT_ENV = "PROJECT_INDEX_PORT"
CONFIG_ENV = "PROJECT_INDEX_CONFIG"
XDG_CONFIG_HOME_ENV = "XDG_CONFIG_HOME"
DEFAULT_PORT = 8786
# `XDG_CONFIG_HOME` が無いか空の文字列か相対パスのときの設定の置き場の親
DEFAULT_CONFIG_HOME = "~/.config"
CONFIG_FILE = "project-index/settings.yaml"
# 端末の設定の、待ち時間の上限を持つトップレベルのキー
TIMEOUTS_KEY = "timeouts"
# フックが使用する待ち時間の上限のキーごとの、既定値と最大の秒数（最小はどれも 1）
HOOK_TIMEOUTS = {"hook_connect_sec": (3, 5), "hook_request_sec": (10, 20)}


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
            return _clean(line[len(prefix) :])
    return None


def _clean(value: str) -> str | None:
    """値からコメントと前後の空白・引用符を除く（空なら `None`）。"""
    return value.split("#", 1)[0].strip().strip("\"'") or None


def nested_value(config: Path, parent: str, key: str) -> str | None:
    """端末の設定の、トップレベルのキーの 1 段下の値を読み取る。"""
    try:
        lines = config.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    prefix = f"{parent}:"
    start = next((index for index, line in enumerate(lines) if line.startswith(prefix)), None)
    if start is None:
        return None
    inline = _clean(lines[start][len(prefix) :])
    # 1 行の書き方（`{親}: {キー: 値, …}`）と、字下げした書き方のどちらか
    items = (
        _block_items(lines[start + 1 :])
        if inline is None
        else [item.strip() for item in inline.strip("{}").split(",")]
    )
    for item in items:
        if item.startswith(f"{key}:"):
            return _clean(item[len(key) + 1 :])
    return None


def _block_items(lines: list[str]) -> list[str]:
    """字下げの無い行の前までの行のうち、最初の子と同じ字下げの行を、字下げを除いて並べる。"""
    items: list[str] = []
    indent: int | None = None
    for line in lines:
        text = line.strip()
        # 空の行とコメントの行
        if not text or text.startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        if depth == 0:
            break
        if indent is None:
            indent = depth
        # 最初の子より深い行は、別のキーの下の行
        if depth == indent:
            items.append(text)
    return items


def hook_timeout(
    env: Mapping[str, str], key: Literal["hook_connect_sec", "hook_request_sec"]
) -> int:
    """フックが使用する待ち時間の上限を、端末の設定か既定値から決める。"""
    default, maximum = HOOK_TIMEOUTS[key]
    value = nested_value(config_path(env), TIMEOUTS_KEY, key)
    # 解釈できない値と範囲外の値は、サーバーの起動が違反として止めるため、既定値で続ける
    if value is None or not value.isdecimal() or not 1 <= int(value) <= maximum:
        return default
    return int(value)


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
