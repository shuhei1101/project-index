"""`replace` の `content` の構文を、子プロセスで並べて確認する。"""

from __future__ import annotations

import json
import logging
import sys
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, TypeAdapter, ValidationError

from project_index.features.validation.check_slots import CHECK_CONCURRENCY, run_parallel
from project_index.features.write.operations import ReplaceOp
from project_index.features.write.session import writes_dates
from project_index.shared.child_process import ScriptError, run_script
from project_index.shared.timeouts import timeout_limit
from project_index.shared.yaml_io import YamlLoadError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.validation.check_slots import CheckSlots
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import Operation
    from project_index.features.write.session import WriteSession
    from project_index.shared.deadline import Deadline

logger = logging.getLogger(__name__)

# content の文字数の合計がこれ以上のときに、子プロセスで確認する
CONTENT_CHECK_MIN_CHARS = 200_000
# `-P`: 作業ディレクトリをモジュールの検索先に加えない
CONTENT_CHECK_COMMAND = (
    sys.executable,
    "-P",
    "-m",
    "project_index.features.write.content_check_worker",
)


class _LoadError(BaseModel):
    """確認の子プロセスが返却する、読み込みの誤り 1 件。"""

    reason: str
    line: int | None
    column: int | None


_RESULTS = TypeAdapter(list[_LoadError | None])


def record_content_errors(
    session: WriteSession, checker: DocumentChecker, operations: Sequence[Operation]
) -> None:
    """`replace` の `content` をまとめて確認し、結果を検査の状態に記録する。"""
    contents: list[str] = []
    for operation in operations:
        if not isinstance(operation, ReplaceOp) or operation.content is None:
            continue
        document = session.docs.get(operation.id or "")
        if document is None:
            continue
        table = session.target.source.table(document.kind)
        # 日時を付ける文書は、適用の中で読み込んだ値を使用するため除く
        if table.records is None and table.sqlite is None and not writes_dates(session, table):
            contents.append(operation.content)
    if contents:
        errors = check_contents(
            contents,
            slots=checker.slots,
            timeout_sec=checker.timeout_sec,
            deadline=session.deadline,
        )
        session.checks.content_errors.update(errors)


def check_contents(
    contents: Sequence[str],
    *,
    slots: CheckSlots,
    timeout_sec: float,
    deadline: Deadline | None,
) -> dict[str, YamlLoadError | None]:
    """`content` の並びを子プロセスに分けて読み込み、内容ごとの読み込みの誤りを返却する。"""
    unique = list(dict.fromkeys(contents))
    # 少ない内容: 子プロセスの起動の時間が短縮を上回るため、操作の適用の中で確認する
    if sum(map(len, unique)) < CONTENT_CHECK_MIN_CHARS:
        return {}
    jobs = [partial(_check_group, group, slots, timeout_sec, deadline) for group in _groups(unique)]
    return {content: error for checked in run_parallel(jobs) for content, error in checked.items()}


def _groups(contents: Sequence[str]) -> list[list[str]]:
    """文字数の合計がそろうように、`CHECK_CONCURRENCY` 個までの組に分ける。"""
    groups: list[list[str]] = [[] for _ in range(CHECK_CONCURRENCY)]
    sizes = [0] * CHECK_CONCURRENCY
    for content in contents:
        smallest = sizes.index(min(sizes))
        groups[smallest].append(content)
        sizes[smallest] += len(content)
    return [group for group in groups if group]


def _check_group(
    group: list[str], slots: CheckSlots, timeout_sec: float, deadline: Deadline | None
) -> dict[str, YamlLoadError | None]:
    """組 1 つを子プロセスで確認する（確認できなければ空を返却し、操作の適用の中で確認する）。"""
    with slots.hold(deadline):
        limit, key = timeout_sec, timeout_limit("script_sec")[1]
        if deadline is not None:
            limit, key = deadline.limited(limit, key)
        try:
            result = run_script(
                CONTENT_CHECK_COMMAND,
                cwd=Path(__file__).parent,
                stdin=json.dumps(group),
                timeout_sec=limit,
                limit_key=key,
            )
            rows = _RESULTS.validate_json(result.stdout)
        except (ScriptError, ValidationError) as error:
            # 期限で止めた確認は、期限の超過にする
            if deadline is not None:
                deadline.check()
            logger.warning("content の構文を子プロセスで確認できなかった（%s）", error)
            return {}
    if len(rows) != len(group):
        logger.warning("content の構文の確認の件数が違う（%d 件中 %d 件）", len(group), len(rows))
        return {}
    return {
        content: None
        if row is None
        else YamlLoadError(row.reason, line=row.line, column=row.column)
        for content, row in zip(group, rows, strict=True)
    }
