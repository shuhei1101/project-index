"""操作の文字列の代わりに指定したファイルの読み込み。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from project_index.features.write.types import WriteRequest, WriteToolRequest

# 1 回の呼び出しで指定したファイルの大きさの合計の上限（バイト）。MCP の要求の本文の上限 4 MiB より小さくする
TEXT_FILES_MAX_BYTES = 3 * 1024 * 1024


def load_text_files(
    request: WriteToolRequest, *, max_bytes: int = TEXT_FILES_MAX_BYTES
) -> WriteRequest:
    """作業場所の配下のファイルを読み込み、ファイルの指定を内容の文字列に置き換えた要求にする。"""
    raise NotImplementedError
