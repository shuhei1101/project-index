"""変更の一覧の比べる前と後の文書の組み立て。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from project_index.features.changes.compare import count_occurrences
from project_index.features.changes.types import (
    LAST_READ_LABEL,
    WORKTREE_LABEL,
    ChangesRequest,
    ContainsChange,
    ContainsQuery,
    RangePoint,
)
from project_index.features.documents.loader import documents_from_text
from project_index.features.documents.types import Document
from project_index.features.history.query import (
    changed_files,
    list_commits,
    read_file_at,
    resolve_ref,
)
from project_index.features.history.types import FileChange, ResolvedRef
from project_index.shared.narrowing import as_yaml_object, is_dict
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore
    from project_index.features.seen.store import SeenStore
    from project_index.features.seen.types import SessionKey
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlObject


SHORT_COMMIT = 7


def _index_files(store: DocumentStore, target: Target) -> dict[str, str]:
    """今の文書の `body_path` → 索引のファイル（`path`）を、`root` からのパスで集める。"""
    return {
        document.body_path: document.path
        for document in store.load(target).documents
        if document.body_path is not None
    }


def _file_reader(work_root: Path, prefix: str, commit: str | None) -> Callable[[str], str | None]:
    """`root` からのパスのファイルを、commit のリビジョン（無ければ作業ツリー）から読む関数を作る。"""

    def read(relative: str) -> str | None:
        git_path = relative if prefix == "." else f"{prefix}/{relative}"
        if commit is not None:
            return read_file_at(work_root, commit, git_path)
        current = work_root / git_path
        return current.read_text(encoding="utf-8") if current.is_file() else None

    return read


def _relative(path: str, prefix: str) -> str:
    """リポジトリの直下からのパスを、配信元の直下（`prefix`）からのパスにする。"""
    return path if prefix == "." else path.removeprefix(f"{prefix}/")


def _with_index_files(
    changes: list[FileChange], prefix: str, indexes: Mapping[str, str]
) -> list[FileChange]:
    """本文のファイルが変わったときは、それを指す索引のファイルも変わったものとして加える。"""
    result = list(changes)
    changed = {change.path for change in changes}
    for change in changes:
        index_path = indexes.get(_relative(change.path, prefix))
        if index_path is None:
            continue
        git_index = index_path if prefix == "." else f"{prefix}/{index_path}"
        if git_index not in changed:
            changed.add(git_index)
            result.append(FileChange(path=git_index, change="modified"))
    return result


def _documents_between(
    store: DocumentStore, target: Target, start_commit: str, end_commit: str | None
) -> tuple[dict[str, Document], dict[str, Document]]:
    """2 つの commit（終点が無ければ作業ツリー）の間の前と後の文書を、ID → 文書で作る。"""
    source = target.source
    repo_root = source.repo_root or source.root
    work_root = target.worktree or repo_root
    prefix = source.root.relative_to(repo_root).as_posix()
    changes = _with_index_files(
        changed_files(work_root, start_commit, end_commit), prefix, _index_files(store, target)
    )
    before: dict[str, Document] = {}
    after: dict[str, Document] = {}
    readers = (
        (_file_reader(work_root, prefix, start_commit), before),
        (_file_reader(work_root, prefix, end_commit), after),
    )
    for change in changes:
        # 配信元の外のファイルは見ない
        if prefix != "." and not change.path.startswith(f"{prefix}/"):
            continue
        relative = _relative(change.path, prefix)
        table = next(
            (row for row in source.config.documents if row.enabled and row.matches(relative)),
            None,
        )
        if table is None:
            continue
        for reader, bucket in readers:
            bucket.update(_read_documents(target, table, relative, reader))
    return before, after


def _read_documents(
    target: Target, table: DocumentTable, relative: str, reader: Callable[[str], str | None]
) -> dict[str, Document]:
    """1 つの端のファイルを読み、文書を ID → 文書で返す（無ければ空）。"""
    text = reader(relative)
    if text is None:
        return {}
    source = target.source
    # 本文のファイルも、索引のファイルと同じ端から読む
    documents, _ = documents_from_text(
        text, source.root, relative, table, source_id=source.id, read_body=reader
    )
    return {document.id: document for document in documents}


def _recorded_document(
    target: Target, table: DocumentTable, doc_id: str, content: str, current: dict[str, Document]
) -> Document | None:
    """前回読んだ内容（`body`）から、比べる前の文書を作る。"""
    source = target.source
    if table.records is None:
        found, _ = documents_from_text(
            content, target.base, f"{doc_id}.yaml", table, source_id=source.id
        )
        return found[0] if found else None
    now = current.get(doc_id)
    if now is None:
        # 今は無い文書は、記録の内容だけを本文にした文書にする
        return Document(
            id=doc_id,
            kind=table.id,
            source_id=source.id,
            path=doc_id,
            record_index=None,
            data={},
            body=content,
            body_path=None,
            metadata={"id": doc_id},
            version="",
            created=None,
            updated=None,
        )
    # 本文のファイルを持つ行は本文だけが変わる。持たない行の本文は要素を書き出した YAML
    data = now.data if table.body_file is not None else _element_data(content, now.data)
    return replace(now, data=data, body=content)


def _element_data(content: str, fallback: YamlObject) -> YamlObject:
    """要素を書き出した YAML を辞書に戻す（読めなければ今の内容）。"""
    try:
        value = load_yaml(content)
    except YamlLoadError:
        return fallback
    return as_yaml_object(value) if is_dict(value) else fallback


def _range_documents(
    store: DocumentStore, target: Target, request: ChangesRequest
) -> tuple[dict[str, Document], dict[str, Document], RangePoint, RangePoint]:
    """区間の前と後の文書を、ID → 文書で作る。"""
    source = target.source
    repo_root = source.repo_root or source.root
    default_ref = source.config.default_ref
    if request.from_ is None:
        msg = "区間の始点がありません"
        raise RuntimeError(msg)
    start = resolve_ref(repo_root, request.from_, date_base=default_ref, argument="from")
    end = (
        resolve_ref(repo_root, request.to, date_base=default_ref, argument="to")
        if request.to is not None
        else None
    )
    before, after = _documents_between(store, target, start.commit, end.commit if end else None)
    from_point = RangePoint(request.from_, start.commit[:SHORT_COMMIT], start.date)
    to_point = (
        RangePoint(request.to or "", end.commit[:SHORT_COMMIT], end.date)
        if end is not None
        else RangePoint(WORKTREE_LABEL)
    )
    return before, after, from_point, to_point


def _word_change(
    before: dict[str, Document],
    after: dict[str, Document],
    query: ContainsQuery,
    from_point: RangePoint,
    to_point: RangePoint,
    found: dict[str, list[ContainsChange]],
    last_seen: dict[str, Document],
) -> None:
    """前と後の文書の語の出現数を比べ、違う文書へ区間の語の増減を足す。"""
    for doc_id in sorted({*before, *after}):
        old, new = before.get(doc_id), after.get(doc_id)
        count_before = count_occurrences(old.body, query) if old else 0
        count_after = count_occurrences(new.body, query) if new else 0
        judged = new or old
        if judged is None:
            msg = "比べる文書がありません"
            raise RuntimeError(msg)
        last_seen[doc_id] = judged
        if count_before != count_after:
            found.setdefault(doc_id, []).append(
                ContainsChange(
                    kind="added" if count_after > count_before else "removed",
                    from_=from_point,
                    to=to_point,
                    count_before=count_before,
                    count_after=count_after,
                )
            )


def _commit_point(commit: str, moment: datetime | None) -> RangePoint:
    """commit の端（`input` を空にして、commit（短縮）と日時を持つ）を作る。"""
    return RangePoint("", commit[:SHORT_COMMIT], moment)


def _word_changes_in_range(
    store: DocumentStore,
    target: Target,
    query: ContainsQuery,
    start: ResolvedRef,
    end: ResolvedRef | None,
) -> tuple[dict[str, list[ContainsChange]], dict[str, Document]]:
    """区間の commit ごとに、親との文書の語の出現数を比べる（マージ commit は見ない）。"""
    source = target.source
    work_root = target.worktree or source.repo_root or source.root
    found: dict[str, list[ContainsChange]] = {}
    last_seen: dict[str, Document] = {}
    steps = list_commits(work_root, start.commit, end.commit if end else "HEAD")
    for step in steps:
        before, after = _documents_between(store, target, step.parent, step.commit)
        _word_change(
            before,
            after,
            query,
            _commit_point(step.parent, step.parent_date),
            _commit_point(step.commit, step.date),
            found,
            last_seen,
        )
    if end is None:
        # 終点が作業ツリーのときは、最後に HEAD と作業ツリーの間も比べる
        head = resolve_ref(work_root, "HEAD", date_base=source.config.default_ref)
        before, after = _documents_between(store, target, head.commit, None)
        _word_change(
            before,
            after,
            query,
            _commit_point(head.commit, head.date),
            RangePoint(WORKTREE_LABEL),
            found,
            last_seen,
        )
    return found, last_seen


@dataclass
class Sides:
    """配信元 1 つの、比べる前と後の文書・区間の端・語の増減。"""

    before: dict[str, Document]
    after: dict[str, Document]
    from_point: RangePoint
    to_point: RangePoint
    word_changes: dict[str, list[ContainsChange]] = field(
        default_factory=dict[str, list[ContainsChange]]
    )
    word_documents: dict[str, Document] = field(default_factory=dict[str, Document])
    read_before: bool = False


def range_sides(store: DocumentStore, target: Target, request: ChangesRequest) -> Sides:
    """区間（`from`・`to`）の前と後の文書と、区間の commit ごとの語の増減を作る。"""
    before, after, from_point, to_point = _range_documents(store, target, request)
    sides = Sides(before, after, from_point, to_point)
    query = request.contains
    if query is None or request.from_ is None:
        return sides
    source = target.source
    repo_root = source.repo_root or source.root
    default_ref = source.config.default_ref
    sides.word_changes, sides.word_documents = _word_changes_in_range(
        store,
        target,
        query,
        resolve_ref(repo_root, request.from_, date_base=default_ref, argument="from"),
        resolve_ref(repo_root, request.to, date_base=default_ref, argument="to")
        if request.to is not None
        else None,
    )
    return sides


def last_read_sides(
    store: DocumentStore,
    seen: SeenStore,
    key: SessionKey | None,
    target: Target,
    request: ChangesRequest,
) -> Sides:
    """この会話で前回読んだ内容と今の文書を、前と後の文書にする。"""
    source = target.source
    last = seen.last_read(key, source.id)
    current = {document.id: document for document in store.load(target).documents}
    before: dict[str, Document] = {}
    for doc_id, record in last.items():
        table = next((r for r in source.config.documents if r.id == record.doc_kind), None)
        if table is None:
            continue
        # 記録の文書の ID は、読んだときの ID に合わせる
        found = _recorded_document(target, table, doc_id, record.content, current)
        if found is not None:
            before[doc_id] = found
    after = {doc_id: current[doc_id] for doc_id in last if doc_id in current}
    earliest = min((record.read_at for record in last.values()), default=None)
    sides = Sides(
        before,
        after,
        RangePoint(LAST_READ_LABEL, None, earliest),
        RangePoint(WORKTREE_LABEL),
        read_before=bool(last),
    )
    if request.contains is not None:
        # 前回読んだ時点から比べる呼び出しは、比べた区間全体を 1 つの区間にする
        _word_change(
            before,
            after,
            request.contains,
            sides.from_point,
            sides.to_point,
            sides.word_changes,
            sides.word_documents,
        )
    return sides
