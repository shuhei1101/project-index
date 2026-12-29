"""git と配信元のスクリプトの子プロセスへ引き継ぐ環境変数の組み立て。"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


def child_process_env(overrides: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """動いているプロセスの環境変数全体に、指定した値を重ねた辞書を返す（値が None のキーは除く）。"""
    merged: dict[str, str | None] = {**os.environ, **(overrides or {})}
    return {key: value for key, value in merged.items() if value is not None}
