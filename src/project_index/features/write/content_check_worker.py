"""標準入力の content の並びを読み込み、読み込みの誤りを標準出力へ返却する子プロセスのエントリーポイント。"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, cast

from project_index.shared.yaml_io import YamlLoadError, load_roundtrip

if TYPE_CHECKING:
    from typing import TextIO


def _load_error(content: str) -> dict[str, str | int | None] | None:
    """`content` の読み込みの誤りを返却する（読み込めれば `None`）。"""
    try:
        load_roundtrip(content)
    except YamlLoadError as error:
        return {"reason": error.reason, "line": error.line, "column": error.column}
    return None


def check_stream(source: TextIO, output: TextIO) -> None:
    """入力の `content` を 1 件ずつ読み込み、誤りの並びを出力する。"""
    contents = cast("list[str]", json.load(source))
    json.dump([_load_error(content) for content in contents], output)


if __name__ == "__main__":
    check_stream(sys.stdin, sys.stdout)
