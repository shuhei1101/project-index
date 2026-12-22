"""判定の子プロセスのエントリーポイント（標準入力の依頼を 1 行ずつ判定し、標準出力へ結果を 1 行ずつ返却する）。"""

from __future__ import annotations

import sys
import traceback
from typing import TYPE_CHECKING

from project_index.features.post_write.classify import classify_path
from project_index.features.post_write.types import JudgeReply, JudgeTask

if TYPE_CHECKING:
    from typing import BinaryIO


def serve_tasks(tasks: BinaryIO, output: BinaryIO) -> None:
    """依頼を 1 行ずつ参照して判定し、結果を 1 行ずつ書き込む。依頼の入力が閉じたら終わる。"""
    # 親のプロセスが終了すると入力が閉じるため、親の異常終了でも自身で終わる
    while line := tasks.readline():
        try:
            reply = JudgeReply(notice=classify_path(JudgeTask.model_validate_json(line)))
        except Exception:  # noqa: BLE001
            # プロセスは終わらせず、索引のサーバーがログに残す
            reply = JudgeReply(error=traceback.format_exc())
        output.write(reply.model_dump_json().encode() + b"\n")
        output.flush()


if __name__ == "__main__":
    serve_tasks(sys.stdin.buffer, sys.stdout.buffer)
