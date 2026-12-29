"""書き込んだパスごとの判定の依頼の作成と、判定の結果からの通知と文面の作成。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.access.workplace import base_of, find_worktree
from project_index.features.post_write.types import (
    NOTICE_PROMPT_ID,
    RULE_INDEX_FILE,
    JudgeFailedError,
    JudgeOutcome,
    JudgeTask,
    Notice,
    PostWriteResponse,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from project_index.features.post_write.notified import NotifiedStore
    from project_index.features.prompt_doc.runtime import PromptSet
    from project_index.features.seen.types import SessionKey
    from project_index.features.sources.types import ServedSource

logger = logging.getLogger(__name__)


def build_tasks(paths: Sequence[str], sources: Sequence[ServedSource]) -> list[JudgeTask]:
    """パスごとに含む配信元を選び、判定の依頼を作る（フォルダはたどらない）。"""
    tasks: list[JudgeTask] = []
    for path in dict.fromkeys(paths):
        located = _locate(Path(path), sources)
        # どの配信元にも含まれないパスは除外する
        if located is None:
            continue
        source, base, relative = located
        tasks.append(
            JudgeTask(
                path=path,
                source=source.id,
                base=base,
                relative=relative,
                documents=[table for table in source.config.documents if table.enabled],
                config_paths=_config_paths(source),
                is_git=source.is_git,
            )
        )
    return tasks


async def judge_tasks(
    tasks: Sequence[JudgeTask], *, judge: Callable[[JudgeTask], Awaitable[Notice | None]]
) -> JudgeOutcome:
    """依頼を 1 件ずつ順に判定し、通知の対象に該当した判定と失敗の有無を返却する。"""
    notices: list[Notice] = []
    failed = False
    for task in tasks:
        try:
            notice = await judge(task)
        except JudgeFailedError:
            logger.exception("書き込みの後の通知の判定に失敗した（%s）", task.path)
            failed = True
            continue
        if notice is not None:
            notices.append(notice)
    return JudgeOutcome(notices=notices, failed=failed)


def build_response(
    key: SessionKey,
    judged: Sequence[Notice],
    *,
    sources: Sequence[ServedSource],
    notified: NotifiedStore,
    prompts: PromptSet,
) -> PostWriteResponse:
    """判定のうち未通知のものを記録し、通知と文面を返却する。"""
    # 並行する要求が先に記録したパスを除く
    fresh = set(notified.take_new(key, [notice.path for notice in judged]))
    notices = [notice for notice in judged if notice.path in fresh]
    if not notices:
        return PostWriteResponse(notices=[], additional_context="")
    # 残った判定の配信元ごとに、エイリアスの行とルールの索引の有無を求める
    aliases, rule_index = _source_lines(notices, sources)
    text = prompts.render(
        NOTICE_PROMPT_ID,
        {
            "notices": [notice.model_dump() for notice in notices],
            "aliases": aliases,
            "rule_index": rule_index,
        },
    )
    logger.info("書き込みの後の通知を返した（%s・%s 件）", key.session_id, len(notices))
    return PostWriteResponse(notices=notices, additional_context=text)


def _source_lines(
    notices: Sequence[Notice], sources: Sequence[ServedSource]
) -> tuple[list[str], list[str]]:
    """通知の配信元のうち、alias_type の行を持つものと、直下に rules.yaml を持つものの ID を返す。"""
    by_id = {source.id: source for source in sources}
    source_ids = list(dict.fromkeys(notice.source for notice in notices))
    aliases = [
        source_id
        for source_id in source_ids
        if any(table.enabled and table.alias_type for table in by_id[source_id].config.documents)
    ]
    rule_index = [
        source_id for source_id in source_ids if (by_id[source_id].root / RULE_INDEX_FILE).is_file()
    ]
    return aliases, rule_index


def _locate(path: Path, sources: Sequence[ServedSource]) -> tuple[ServedSource, Path, str] | None:
    """パスを含む最初の配信元と、文書の相対パスを解くフォルダと、そこからの相対パスを返す。"""
    for source in sources:
        # ワークツリーの中なら、リポジトリからの相対位置をつないだフォルダから解く
        base = base_of(source, find_worktree(source, path))
        if path.is_relative_to(base):
            return source, base, path.relative_to(base).as_posix()
    return None


def _config_paths(source: ServedSource) -> list[str]:
    """配信元の設定ファイルの、配信元のフォルダからのパスを返す（ワークツリーでも同じパス）。"""
    # 配信元のフォルダの外部にある設定ファイルは、範囲のファイルにならない
    return [
        config_file.relative_to(source.root).as_posix()
        for config_file in source.config_files
        if config_file.is_relative_to(source.root)
    ]
