"""複数の文書の検査のスクリプトと mdmark の点検を、並べて起動する。"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from project_index.features.validation.check_slots import run_parallel
from project_index.features.validation.markdown import (
    MarkdownCheck,
    changed_markdown,
    check_markdown_values,
    uses_markdown,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import ServedSource
    from project_index.features.validation.markdown import UncheckedKey
    from project_index.features.validation.service import DocumentChecker
    from project_index.shared.deadline import Deadline
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlMapping


def _write_validators(source: ServedSource, kind: str) -> list[str]:
    """種類の行の `validators` のうち、書き込みの時点で文書ごとに起動する検査の ID を返却する。"""
    table = source.table(kind)
    # SQLite の表の行は検査しない
    if table.sqlite is not None:
        return []
    entries = [source.script("validators", validator_id) for validator_id in table.validators]
    return [entry.id for entry in entries if "write" in entry.on and entry.input != "documents"]


def check_scripts(
    checker: DocumentChecker,
    target: Target,
    documents: Sequence[Document],
    *,
    deadline: Deadline | None,
) -> list[list[Violation]]:
    """文書ごとの書き込みの `validators[]` を並べて起動し、文書ごとの違反を返却する。"""
    pairs = [
        (position, validator_id)
        for position, document in enumerate(documents)
        for validator_id in _write_validators(target.source, document.kind)
    ]
    results = run_parallel(
        [
            partial(checker.run_validator, target, documents[position], validator_id, deadline)
            for position, validator_id in pairs
        ]
    )
    found: list[list[Violation]] = [[] for _ in documents]
    for (position, _), (violations, _) in zip(pairs, results, strict=True):
        found[position].extend(violations)
    return found


class _MarkdownRun:
    """1 回の並列の点検で共有する、点検の条件と止めた理由。"""

    def __init__(
        self,
        checker: DocumentChecker,
        target: Target,
        stopped: str | None,
        deadline: Deadline | None,
    ) -> None:
        self.stopped = stopped
        self._checker = checker
        self._target = target
        self._deadline = deadline

    def check(self, path: str, text: str) -> MarkdownCheck:
        """値 1 件を点検する。枠を得た時点で止めた理由があれば、mdmark を起動しない。"""
        with self._checker.slots.hold(self._deadline):
            result = check_markdown_values(
                {path: text},
                cwd=self._target.base,
                timeout_sec=self._checker.timeout_sec,
                stopped=self.stopped,
                deadline=self._deadline,
            )
            # 枠を解放する前に共有する: 次に枠を得た値が必ず参照する
            if result.stopped is not None:
                self.stopped = result.stopped
        return result


def check_markdown_documents(
    checker: DocumentChecker,
    target: Target,
    items: Sequence[tuple[Document, YamlMapping | None]],
    *,
    stopped: str | None,
    deadline: Deadline | None,
) -> list[MarkdownCheck]:
    """文書ごとの変えた Markdown の値を、並べて mdmark で点検する（`items` は文書と操作の前の内容）。"""
    schemas = {
        kind: checker.store.row_schema(target, kind)
        for kind in dict.fromkeys(document.kind for document, _ in items)
    }
    # Markdown のキーを宣言しない種類は、値の抽出を省く
    marked = {kind for kind, schema in schemas.items() if uses_markdown(schema)}
    values = [
        (position, path, text)
        for position, (document, previous) in enumerate(items)
        if document.kind in marked
        for path, text in changed_markdown(document.data, previous, schemas[document.kind]).items()
    ]
    run = _MarkdownRun(checker, target, stopped, deadline)
    results = run_parallel([partial(run.check, path, text) for _, path, text in values])
    violations: list[list[Violation]] = [[] for _ in items]
    unchecked: list[list[UncheckedKey]] = [[] for _ in items]
    for (position, _, _), result in zip(values, results, strict=True):
        violations[position].extend(result.violations)
        unchecked[position].extend(result.unchecked)
    return [
        MarkdownCheck(violations=found, unchecked=keys, stopped=run.stopped)
        for found, keys in zip(violations, unchecked, strict=True)
    ]
