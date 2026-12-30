"""ディスクのキャッシュのパスを使用した順に並べる記録。"""

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


class UseOrder:
    """ディスクのキャッシュのパスを、このプロセスで使用した順と更新日時で古い順に並べる。"""

    def __init__(self) -> None:
        # 記録するたびに 1 つ進める番号
        self._count = 0
        # パスと、最後に使用したときの `_count` の値
        self._used: dict[Path, int] = {}
        self._guard = threading.Lock()

    def touch(self, path: Path) -> None:
        """パスを最後に使用したパスとして記録する。"""
        with self._guard:
            self._count += 1
            self._used[path] = self._count

    def forget(self, path: Path) -> None:
        """削除したパスを記録から除く。"""
        with self._guard:
            self._used.pop(path, None)

    def clear(self) -> None:
        """全てのパスを記録から除く。"""
        with self._guard:
            self._used.clear()

    def number_of(self, path: Path) -> int | None:
        """パスを最後に使用した際の番号を返却する（記録が無ければ `None`）。"""
        with self._guard:
            return self._used.get(path)

    def oldest_first(self, paths: Iterable[Path]) -> list[Path]:
        """パスを使用した順の古いものから並べて返却する。"""
        with self._guard:
            used = dict(self._used)
        targets = list(paths)
        # 記録の無いパス（前のプロセスが作ったもの）は、記録のあるパスより前に、更新日時と名前の順で並べる
        unrecorded = sorted(
            (path for path in targets if path not in used),
            key=lambda path: (_mtime_ns(path), path.name),
        )
        recorded = sorted((path for path in targets if path in used), key=lambda path: used[path])
        return unrecorded + recorded


def _mtime_ns(path: Path) -> int:
    """パスの更新日時（ナノ秒）を返却する（取れなければ 0）。"""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        # 並べる間に消えたパスは最も古いものとして扱う
        return 0
