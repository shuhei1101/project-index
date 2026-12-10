from __future__ import annotations

import json
import logging
import sys
from typing import TYPE_CHECKING

from project_index.shared.logger import JsonLinesFormatter, get_logger

if TYPE_CHECKING:
    from types import TracebackType


def _record(message: str, *args: object, **extra: object) -> logging.LogRecord:
    """`WARNING` のログの記録を作る。"""
    record = logging.LogRecord("project_index.x", logging.WARNING, __file__, 1, message, args, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_lines_formatter() -> None:
    """項目と日本語（正常系）。"""
    # 準備
    record = _record("知らないキーがある（%s）", "prot")
    # 実行
    line = JsonLinesFormatter().format(record)
    # 検証
    value = json.loads(line)
    assert "\n" not in line
    assert "知らないキーがある（prot）" in line
    assert value["level"] == "WARNING"
    assert value["name"] == "project_index.x"
    assert value["msg"] == "知らないキーがある（prot）"
    assert value["ts"].endswith("+00:00")


def test_json_lines_formatter_when_extra() -> None:
    """extra の項目（正常系）。"""
    # 準備
    record = _record("配信元を読み込んだ", source="a", count=2)
    # 実行
    value = json.loads(JsonLinesFormatter().format(record))
    # 検証
    assert value["source"] == "a"
    assert value["count"] == 2
    assert "args" not in value
    assert "lineno" not in value


def _exc_info() -> tuple[type[BaseException], BaseException, TracebackType | None]:
    """`ValueError` を送出して捕まえた例外の情報を返す。"""
    try:
        message = "壊れた"
        raise ValueError(message)
    except ValueError:
        kind, error, traceback = sys.exc_info()
        assert kind is not None
        assert error is not None
        return kind, error, traceback


def test_json_lines_formatter_when_exception() -> None:
    """例外（正常系）。"""
    # 準備
    record = logging.LogRecord(
        "project_index.x", logging.ERROR, __file__, 1, "失敗した", (), _exc_info()
    )
    # 実行
    line = JsonLinesFormatter().format(record)
    # 検証
    value = json.loads(line)
    assert "\n" not in line
    assert "ValueError: 壊れた" in value["exc"]


def test_get_logger() -> None:
    """名前のロガー（正常系）。"""
    # 実行
    logger = get_logger("project_index.x")
    # 検証
    assert logger.name == "project_index.x"
