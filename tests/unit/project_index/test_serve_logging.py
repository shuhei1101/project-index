from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from project_index.serve_logging import LOG_FILE, close_logging, setup_logging

if TYPE_CHECKING:
    from pathlib import Path


def test_setup_logging_writes_json_lines(tmp_path: Path) -> None:
    """ファイルに JSON Lines を書く（正常系）。"""
    # 準備
    logger = logging.getLogger("project_index.test_serve_logging")
    handlers = setup_logging(tmp_path, level="WARNING")
    # 実行
    logger.info("出さない行")
    logger.warning("知らないキーがある（%s）", "prot")
    close_logging(handlers)
    # 検証
    lines = (tmp_path / LOG_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    value = json.loads(lines[0])
    assert value["level"] == "WARNING"
    assert value["msg"] == "知らないキーがある（prot）"
