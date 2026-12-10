"""`project-index serve` のログの出力先（標準エラーと、回転するログのファイル）の設定。"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING

from project_index.shared.logger import JsonLinesFormatter

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.shared.settings import LogLevel

LOG_FILE = "project-index.log"
LOG_MAX_BYTES = 5_000_000
LOG_BACKUPS = 3


class _ClosedDropRotatingFileHandler(RotatingFileHandler):
    """閉じた後に届いたログを捨て、ファイルを開き直さない `RotatingFileHandler`。

    root のロガーから除外する前にハンドラーを掴んだ裏のスレッドが、閉じた後にログを出しても、
    閉じられないファイルを残さない。
    """

    # 閉じたか。`self.lock` の中で `close()` が記録し、`emit` が参照する
    _closed_for_emit: bool = False

    def close(self) -> None:
        """閉じたことを記録してから、ファイルを閉じる。"""
        # `self.lock` は RLock なので、`super().close()` が同じロックを取り直せる
        self.acquire()
        try:
            self._closed_for_emit = True
            super().close()
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        """閉じた後なら記録を捨て、閉じる前ならファイルへ出力する。"""
        # 閉じたか（`close()` と同じ `self.lock` の中で呼ばれるので、閉じる処理と競合しない）
        if self._closed_for_emit:
            # 閉じた後: 開き直さずに捨てる
            return
        super().emit(record)


def setup_logging(log_dir: Path, *, level: LogLevel) -> list[logging.Handler]:
    """ログを JSON Lines で標準エラーと `{log_dir}/project-index.log` に書く設定にし、足したハンドラを返す。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = JsonLinesFormatter()
    handlers: list[logging.Handler] = [
        logging.StreamHandler(sys.stderr),
        _ClosedDropRotatingFileHandler(
            log_dir / LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        ),
    ]
    root = logging.getLogger()
    root.setLevel(level)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    return handlers


def close_logging(log_handlers: list[logging.Handler]) -> None:
    """足したログのハンドラを外して閉じる。"""
    root = logging.getLogger()
    for handler in log_handlers:
        root.removeHandler(handler)
        handler.close()
