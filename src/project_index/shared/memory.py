"""プロセスの RSS の取得と、解放済みの領域の OS への返却。"""

from __future__ import annotations

import ctypes
import os

__all__ = ["read_rss_bytes", "trim_free_memory"]


def read_rss_bytes() -> int | None:
    """今のプロセスの RSS をバイト数で返却する（取得できなければ `None`）。"""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            pages = int(statm.read().split()[1])
    except OSError, ValueError, IndexError:
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


def trim_free_memory() -> bool:
    """解放済みの領域を OS に返却する（`malloc_trim` の無い環境では何もせずに `False`）。"""
    try:
        malloc_trim = ctypes.CDLL(None).malloc_trim
    except OSError, AttributeError:
        return False
    malloc_trim(0)
    return True
