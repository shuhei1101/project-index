"""git の時間切れなどの一時的な失敗の違反と、理由の文面の組み立て。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Iterable

    from project_index.integrations.git import GitError

# 配信元の一覧が再試行する読み込みの理由に追加する文面
RETRY_NOTE = "自動で再試行します"
# `check_project`・`try_convert` の理由に追加する文面（結果を配信に反映せず、自動では再試行しない）
RECHECK_NOTE = "もう一度検査してください"
# 作業場所の配信元の理由に追加する文面（結果をキャッシュしないため、次の要求が再度読み込む）
REREAD_NOTE = "次の要求で再度読み込みます"


@dataclass(frozen=True, slots=True, kw_only=True)
class TemporaryViolation(Violation):
    """再試行で解消し得る失敗を表す違反（型のみで設定の違反と区別する）。"""


def temporary_violation(path: str, error: GitError) -> TemporaryViolation:
    """一時的な git の失敗から、キーのパスと理由を持つ違反を作る。"""
    return TemporaryViolation(path=path, rule=f"一時的な理由で読み込みに失敗しました（{error}）")


def with_note(violation: Violation, note: str) -> Violation:
    """一時的な失敗の違反のみに、次に起きることの案内を追加する。"""
    if not isinstance(violation, TemporaryViolation):
        return violation
    return replace(violation, rule=f"{violation.rule}。{note}")


def temporary_reason(violations: Iterable[Violation]) -> str | None:
    """違反の並びから、最初の一時的な失敗の理由を取り出す。"""
    for violation in violations:
        if isinstance(violation, TemporaryViolation):
            return f"{violation.path}: {violation.rule}"
    return None
