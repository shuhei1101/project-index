"""ログを JSON Lines の 1 行にするフォーマッタと、モジュールごとのロガーの取得。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import override

# LogRecord が持つ属性の名前（extra の項目として出さない）
_RESERVED = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", (), None)).keys() | {"message", "asctime"}
)


class JsonLinesFormatter(logging.Formatter):
    """ログの記録を `ts`・`level`・`name`・`msg` と extra の項目・`exc` を持つ 1 行の JSON にする。"""

    @override
    def format(self, record: logging.LogRecord) -> str:
        """ログの記録を改行を含まない 1 行の JSON にする。"""
        value: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "name": record.name,
            "msg": record.getMessage(),
        }
        # extra で指定した項目（LogRecord の予約の属性でないもの）を加える
        value.update({key: item for key, item in vars(record).items() if key not in _RESERVED})
        # 例外があればトレースバックを加える
        if record.exc_info:
            value["exc"] = self.formatException(record.exc_info)
        return json.dumps(value, ensure_ascii=False, default=str)


def get_logger(name: str) -> logging.Logger:
    """モジュールの名前のロガーを返す。"""
    return logging.getLogger(name)
