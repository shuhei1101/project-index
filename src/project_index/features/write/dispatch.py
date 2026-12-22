"""操作の並びの適用と、書き込みの後の生成・期限・読み取り専用の種類の確認。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, assert_never

from project_index.features.access.types import Target, script_at
from project_index.features.sources.scripts import run_script_at
from project_index.features.sources.types import (
    DocumentTable,
    ServedSource,
)
from project_index.features.write.operations import (
    CreateOp,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    UpdateOp,
)
from project_index.features.write.types import (
    DeleteTarget,
    WriteResultItem,
)
from project_index.shared.child_process import ScriptError
from project_index.shared.errors import (
    InvalidArgumentError,
    ProjectIndexError,
    ReadOnlyKindError,
    ValidationFailedError,
    Violation,
    WriteDeadlineExceededError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.seen.types import LastRead
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.operations import Operation
    from project_index.features.write.session import WriteSession
    from project_index.shared.deadline import CallLimits, Deadline

from project_index.features.write.op_create import apply_create
from project_index.features.write.op_rename import apply_rename
from project_index.features.write.op_replace_text import apply_replace_text
from project_index.features.write.op_update import apply_update
from project_index.features.write.record_appends import merge_record_appends
from project_index.features.write.session import prefixed_violations

logger = logging.getLogger(__name__)


def run_generators(
    target: Target,
    tables: list[DocumentTable],
    paths: list[Path],
    timeout_sec: float,
    respond_by: Deadline | None = None,
) -> None:
    """`after_write` の生成を、ID の重なりを除いて順に動かす（応答の上限までの時間で切る）。"""
    done: set[str] = set()
    for table in tables:
        for generator_id in table.after_write:
            if generator_id in done:
                continue
            done.add(generator_id)
            limit = timeout_sec if respond_by is None else respond_by.cap(timeout_sec)
            # 応答の上限まで時間が無い: 生成を動かさない（書き込みの結果は変えない）
            if limit <= 0:
                logger.warning(
                    "応答の上限までの時間が無いため書き込み後の生成を実行しなかった（%s・%s）",
                    target.source.id,
                    generator_id,
                )
                continue
            try:
                entry = target.source.script("generators", generator_id)
                run_script_at(
                    entry.run,
                    cwd=target.config_base,
                    args=[str(path) for path in paths],
                    timeout_sec=limit,
                    at=script_at(target),
                )
            except (ScriptError, KeyError) as error:
                logger.warning(
                    "書き込み後の生成に失敗した（%s・%s・%s）",
                    target.source.id,
                    generator_id,
                    error,
                )


def check_before_write(limits: CallLimits | None) -> None:
    """ファイルを置き換える前に書き込みの期限を確かめる（過ぎていれば何も書かずに超過を送る）。"""
    if limits is not None:
        limits.write_deadline.check()


def atomic_error(failures: list[tuple[int, ProjectIndexError]]) -> ProjectIndexError:
    """まとめて当てる要求で失敗した操作があるときに送る例外を作る。"""
    first = failures[0][1]
    # 検査の不合格: 全ての操作の違反を添字つきのパスでまとめる
    if isinstance(first, ValidationFailedError):
        violations = [
            violation
            for index, error in failures
            if isinstance(error, ValidationFailedError)
            for violation in prefixed_violations(index, error)
        ]
        return ValidationFailedError(
            message=f"検査に通らない操作があります: {len(violations)} 件",
            violations=violations,
            next_steps=["違反を修正してから再実行してください"],
        )
    # 引数の誤り: 最初に失敗した操作の違反を、添字つきのパスにして送る
    if isinstance(first, InvalidArgumentError):
        return InvalidArgumentError(
            message=first.message,
            violations=prefixed_violations(failures[0][0], first),
            next_steps=first.next_steps,
        )
    return first


def _read_only_kind(
    source: ServedSource, docs: Mapping[str, Document], operation: Operation
) -> str | None:
    """操作が SQLite の表の行の種類を指すなら、その種類を返す（`replace_text` は対象にしない）。"""
    match operation:
        case ReplaceTextOp():
            return None
        case CreateOp():
            kind = operation.kind
        case UpdateOp() | ReplaceOp() | RenameOp():
            document = docs.get(operation.id or "")
            kind = None if document is None else document.kind
        case _:
            assert_never(operation)
    if kind is None or kind not in {row.id for row in source.config.documents}:
        return None
    return kind if source.table(kind).sqlite is not None else None


def _read_only_error(kinds: list[str], positions: list[str]) -> ReadOnlyKindError:
    """SQLite の表の行の種類への操作を断る例外を作る。"""
    names = "・".join(dict.fromkeys(kinds))
    return ReadOnlyKindError(
        message=f"{names} は SQLite の表の行の種類で、読み取り専用です（{', '.join(positions)}）",
        kind=kinds[0],
        positions=positions,
        next_steps=["SQLite の表の行は、データを持つアプリで書き換えてください"],
    )


def check_read_only(
    source: ServedSource,
    docs: Mapping[str, Document],
    operations: Sequence[Operation],
    name: str = "operations",
) -> None:
    """SQLite の表の行の種類を指す操作があれば、適用する前に断る。"""
    found = [
        (kind, f"{name}[{index}]")
        for index, operation in enumerate(operations)
        if (kind := _read_only_kind(source, docs, operation)) is not None
    ]
    if found:
        raise _read_only_error([kind for kind, _ in found], [position for _, position in found])


def check_read_only_deletes(
    source: ServedSource,
    docs: Mapping[str, Document],
    targets: Sequence[DeleteTarget],
    name: str = "targets",
) -> None:
    """SQLite の表の行の文書を消す対象があれば、消す前に断る。"""
    found = [
        (document.kind, f"{name}[{index}]")
        for index, item in enumerate(targets)
        if (document := docs.get(item.id)) is not None
        and source.table(document.kind).sqlite is not None
    ]
    if found:
        raise _read_only_error([kind for kind, _ in found], [position for _, position in found])


def sqlite_documents(store: DocumentStore, source: ServedSource) -> dict[str, Document]:
    """配信元の SQLite の表の行の文書を ID で引く辞書を返す（取得・取り込みの前に断るために使う）。"""
    tables = [row for row in source.config.documents if row.enabled and row.sqlite is not None]
    if not tables:
        return {}
    rows, _ = store.sqlite_documents(Target(source, source.root, None, None, "read"), tables)
    return {document.id: document for document in rows}


@dataclass
class AppliedOperations:
    """操作を順に当てた結果（行・失敗・書いた文書の ID と種類の行）。"""

    results: list[WriteResultItem] = field(default_factory=list[WriteResultItem])
    failures: list[tuple[int, ProjectIndexError]] = field(
        default_factory=list[tuple[int, ProjectIndexError]]
    )
    ids: list[str] = field(default_factory=list[str])
    tables: list[DocumentTable] = field(default_factory=list[DocumentTable])


def apply_operations(
    session: WriteSession,
    checker: DocumentChecker,
    operations: list[Operation],
    last_reads: Mapping[str, LastRead],
    now: datetime,
    *,
    atomic: bool = True,
) -> AppliedOperations:
    """操作を順に当て、全ての操作の後にまとめての入力の検査を実行する。失敗した操作は `failed` の行にして次へ進む。

    `atomic` でないときは、まとめての入力の検査に合格しない操作を除いて適用し直す。
    """
    initial = session.snapshot()
    excluded: dict[int, ValidationFailedError] = {}
    while True:
        applied, written = _apply_each(
            session, checker, operations, last_reads, now, excluded=excluded
        )
        found = _batch_failures(session, checker, written)
        if not found:
            # まとめて当てる要求で失敗した操作がある: 書き込まないため、ファイルの内容にまとめない
            if not (atomic and applied.failures):
                for path in dict.fromkeys(path for path, _ in session.appends.elements):
                    session.check_deadline()
                    merge_record_appends(session, path)
            return applied
        if atomic:
            _mark_failed(applied, operations, found)
            return applied
        # 違反のあった操作を除外して、最初の状態から適用し直す
        session.restore(initial)
        excluded.update(found)


def _apply_each(
    session: WriteSession,
    checker: DocumentChecker,
    operations: list[Operation],
    last_reads: Mapping[str, LastRead],
    now: datetime,
    *,
    excluded: Mapping[int, ValidationFailedError],
) -> tuple[AppliedOperations, dict[str, tuple[int, Document]]]:
    """操作を順に当て、結果と、書き換えた文書（文書の ID → 操作の添字と文書）を返す。"""
    applied = AppliedOperations()
    created_ids: set[str] = set()
    # 文書の ID → 最後に書き換えた操作の添字と文書
    written: dict[str, tuple[int, Document]] = {}
    for index, operation in enumerate(operations):
        session.check_deadline()
        # まとめての入力の検査で除外した操作: 適用せずに失敗にする
        if index in excluded:
            _append_failure(applied, operation, index, excluded[index])
            continue
        # 複数の文書を書き換える操作は、途中で失敗したら操作の前の状態へ戻す
        snapshot = session.snapshot()
        try:
            done = apply_one(session, checker, operation, index, last_reads, created_ids, now)
        except WriteDeadlineExceededError:
            # 期限の超過は操作の失敗にせず、`atomic` によらず全体を止める
            raise
        except ProjectIndexError as error:
            session.restore(snapshot)
            _append_failure(applied, operation, index, error)
            continue
        for item, table in done:
            applied.results.append(item)
            applied.ids.append(item.id or "")
            applied.tables.append(table)
            document = session.docs.get(item.id or "")
            if document is not None:
                written[document.id] = (index, document)
    return applied, written


def _append_failure(
    applied: AppliedOperations, operation: Operation, index: int, error: ProjectIndexError
) -> None:
    """失敗した操作を `failures` と `failed` の結果の行に加える。"""
    applied.failures.append((index, error))
    applied.results.append(
        WriteResultItem(
            index=index,
            id=None if isinstance(operation, ReplaceTextOp) else operation.id,
            status="failed",
            errors=prefixed_violations(index, error),
        )
    )


def _batch_failures(
    session: WriteSession, checker: DocumentChecker, written: Mapping[str, tuple[int, Document]]
) -> dict[int, ValidationFailedError]:
    """書き換えた文書をまとめての入力の検査にかけ、違反のあった操作の添字ごとに例外をまとめる。"""
    if not written:
        return {}
    entries = list(written.values())
    results = checker.check_batch(
        session.target,
        [document for _, document in entries],
        on="write",
        deadline=session.deadline,
    )
    grouped: dict[int, list[Violation]] = {}
    for (index, _), violations in zip(entries, results, strict=True):
        if violations:
            grouped.setdefault(index, []).extend(violations)
    return {
        index: ValidationFailedError(
            message=f"検査に通らない操作があります: {len(violations)} 件", violations=violations
        )
        for index, violations in grouped.items()
    }


def _mark_failed(
    applied: AppliedOperations,
    operations: list[Operation],
    found: Mapping[int, ValidationFailedError],
) -> None:
    """まとめての入力の検査に合格しない操作の結果の行を `failed` に置き換える。"""
    results: list[WriteResultItem] = []
    ids: list[str] = []
    tables: list[DocumentTable] = []
    # `ids`・`tables` は成功した結果の行と同じ順に並ぶ
    successes = iter(zip(applied.ids, applied.tables, strict=True))
    for item in applied.results:
        if item.status == "failed":
            results.append(item)
            continue
        doc_id, table = next(successes)
        if item.index in found:
            continue
        results.append(item)
        ids.append(doc_id)
        tables.append(table)
    for index in sorted(found):
        error = found[index]
        applied.failures.append((index, error))
        operation = operations[index]
        results.append(
            WriteResultItem(
                index=index,
                id=None if isinstance(operation, ReplaceTextOp) else operation.id,
                status="failed",
                errors=prefixed_violations(index, error),
            )
        )
    applied.failures.sort(key=lambda failure: failure[0])
    results.sort(key=lambda item: item.index)
    applied.results = results
    applied.ids = ids
    applied.tables = tables


def apply_one(
    session: WriteSession,
    checker: DocumentChecker,
    operation: Operation,
    index: int,
    last_reads: Mapping[str, LastRead],
    created_ids: set[str],
    now: datetime,
) -> list[tuple[WriteResultItem, DocumentTable]]:
    """操作 1 件を当てて検査し、通れば記録する（結果の行は、書き換えた文書ごと）。"""
    # SQLite の表の行の種類への操作: この操作だけを断る
    read_only = _read_only_kind(session.target.source, session.docs, operation)
    if read_only is not None:
        raise _read_only_error([read_only], [f"operations[{index}]"])
    match operation:
        case CreateOp():
            return [apply_create(session, checker, operation, index, created_ids, now)]
        case RenameOp():
            return apply_rename(session, checker, operation, index, last_reads, now)
        case ReplaceTextOp():
            return apply_replace_text(session, checker, operation, index, now)
        case UpdateOp() | ReplaceOp():
            return [apply_update(session, checker, operation, index, last_reads, now)]
        case _:
            assert_never(operation)
