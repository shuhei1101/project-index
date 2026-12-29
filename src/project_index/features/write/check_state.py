"""1 回の書き込みの検査の結果と、後でまとめて実行する検査の保持。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from project_index.features.documents.types import Document
from project_index.features.validation.markdown import UncheckedKey
from project_index.features.validation.parallel_checks import (
    check_markdown_documents,
    check_scripts,
)
from project_index.shared.errors import Violation
from project_index.shared.json_types import YamlMapping
from project_index.shared.yaml_io import YamlLoadError

if TYPE_CHECKING:
    from project_index.features.access.types import Target
    from project_index.features.validation.service import DocumentChecker
    from project_index.shared.deadline import Deadline

# 文書ごとの検査の結果（違反と点検できなかったキー）
type CheckResult = tuple[list[Violation], list[UncheckedKey]]


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingCheck:
    """操作を適用した時点の文書 1 件の、まだ実行していない検査。"""

    # 検査の入力のハッシュ
    key: str
    document: Document
    # 操作の前の内容（変えた Markdown の値を求める相手）
    previous: YamlMapping | None
    # 結果の行の `unchecked` と同じ並び。検査の後に、点検できなかったキーを追加する
    unchecked: list[UncheckedKey]


@dataclass
class CheckState:
    """1 回の書き込みで使用する、検査の結果と実行の方法（`snapshot`・`restore` の対象にしない）。"""

    # 検査の入力のハッシュ → 違反と点検できなかったキー
    results: dict[str, CheckResult] = field(default_factory=dict[str, "CheckResult"])
    pending: list[PendingCheck] = field(default_factory=list[PendingCheck])
    # True の間は、スクリプトと mdmark の点検を `pending` に加える
    deferring: bool = False
    # mdmark の CLI が無い・制限時間を超えたときの理由。後の点検を飛ばす
    markdown_stopped: str | None = None
    # `replace` の `content` → 読み込みの誤り（`None` は読み込める）
    content_errors: dict[str, YamlLoadError | None] = field(
        default_factory=dict[str, "YamlLoadError | None"]
    )


def run_pending_checks(
    state: CheckState,
    checker: DocumentChecker,
    target: Target,
    *,
    deadline: Deadline | None,
) -> bool:
    """保持した検査を並べて実行して結果を記録し、違反があるかを返却する。"""
    pending, state.pending = state.pending, []
    # 同じ入力は 1 回のみ検査し、結果がある入力は検査しない
    todo = list({item.key: item for item in pending if item.key not in state.results}.values())
    scripts = check_scripts(checker, target, [item.document for item in todo], deadline=deadline)
    passed: list[PendingCheck] = []
    for item, violations in zip(todo, scripts, strict=True):
        state.results[item.key] = (violations, [])
        if not violations:
            passed.append(item)
    # スクリプトの検査に合格した文書のみ、mdmark で点検する
    markdowns = check_markdown_documents(
        checker,
        target,
        [(item.document, item.previous) for item in passed],
        stopped=state.markdown_stopped,
        deadline=deadline,
    )
    for item, markdown in zip(passed, markdowns, strict=True):
        state.results[item.key] = (markdown.violations, markdown.unchecked)
        state.markdown_stopped = markdown.stopped
    for item in pending:
        item.unchecked.extend(state.results[item.key][1])
    return any(state.results[item.key][0] for item in pending)
