from __future__ import annotations

import ctypes
from typing import TYPE_CHECKING

from project_index.shared.memory import read_rss_bytes, trim_free_memory

if TYPE_CHECKING:
    import pytest


def test_read_rss_bytes() -> None:
    """Linux では正の値（正常系）。"""
    # 実行
    result = read_rss_bytes()
    # 検証
    assert result is not None
    assert result > 0


def test_trim_free_memory() -> None:
    """glibc では返却の関数を呼ぶ（正常系）。"""
    # 実行
    result = trim_free_memory()
    # 検証
    assert result is True


def test_trim_free_memory_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """`malloc_trim` の無い環境では何もしない（正常系）。"""

    # 準備
    def without_trim(_name: str | None) -> object:
        return object()

    monkeypatch.setattr(ctypes, "CDLL", without_trim)
    # 実行
    result = trim_free_memory()
    # 検証
    assert result is False
