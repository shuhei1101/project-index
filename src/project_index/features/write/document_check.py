"""書き換えた文書の検査と、通ったときの記録。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.documents.field_write import set_field
from project_index.features.write.check_state import PendingCheck
from project_index.features.write.hints import attach_schema_hints
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
)
from project_index.shared.hashing import value_hash
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import (
    ItemPath,
    dump_roundtrip,
    flow_entries_without_value,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from project_index.features.documents.types import Document
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.markdown import UncheckedKey
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping, YamlObject

from project_index.features.write.record_appends import append_record, next_record_index
from project_index.features.write.session import new_document


def check_and_commit(
    session: WriteSession,
    checker: DocumentChecker,
    table: DocumentTable,
    path: str,
    text: str,
    *,
    index: int | None,
    doc_id: str | None,
    new: bool,
    previous: YamlMapping | None,
    bodies: Mapping[str, str] | None = None,
) -> tuple[Document, list[UncheckedKey]]:
    """新しい内容を文書にして検査し、通れば記録する（点検できなかった Markdown のキーも返す）。"""
    documents = session.build(path, text, table, bodies)
    if not documents:
        raise _unreadable()
    document = new_document(documents, index, doc_id)
    key = value_hash([path, text, bodies, previous, new, index, doc_id])

    def flow_violations() -> list[Violation]:
        return _flow_violations(
            _document_entries(text, _worktree_text(session, path), table, document)
        )

    unchecked = _checked(
        session, checker, document, key, flow_violations, new=new, previous=previous
    )
    session.bodies.update(bodies or {})
    session.commit(path, text, table, documents)
    return document, unchecked


def check_and_append(
    session: WriteSession,
    checker: DocumentChecker,
    table: DocumentTable,
    path: str,
    element: YamlObject,
    *,
    bodies: Mapping[str, str],
) -> tuple[Document, list[UncheckedKey]]:
    """`records` の配列へ追加する要素だけを文書にして検査し、通れば保持する（点検できなかった Markdown のキーも返す）。"""
    if table.records is None:
        msg = "文書の行に records がありません"
        raise RuntimeError(msg)
    index = next_record_index(session, path, table.records)
    # ファイル全体は読まず、追加する要素 1 件だけの配列を持つ内容にする
    file_map = CommentedMap()
    set_field(file_map, table.records, [element])
    text = dump_roundtrip(file_map)
    documents = session.build(path, text, table, bodies, first_index=index)
    if not documents:
        raise _unreadable()
    document = documents[0]
    prefix: ItemPath = (*table.records.split("."), 0)

    def flow_violations() -> list[Violation]:
        return _flow_violations(_entry_paths(text, prefix, path))

    unchecked = _checked(
        session,
        checker,
        document,
        value_hash([path, text, bodies, index]),
        flow_violations,
        new=True,
        previous=None,
    )
    session.bodies.update(bodies)
    append_record(session, table.records, element, document)
    return document, unchecked


def _unreadable() -> ValidationFailedError:
    """内容から文書を作れないときの例外。"""
    return ValidationFailedError(
        message="検査に通らない操作があります: 1 件",
        violations=[Violation(path="$", rule="文書として読み込めません")],
    )


def _checked(
    session: WriteSession,
    checker: DocumentChecker,
    document: Document,
    key: str,
    flow_violations: Callable[[], list[Violation]],
    *,
    new: bool,
    previous: YamlMapping | None,
) -> list[UncheckedKey]:
    """文書を検査し、違反があれば送出する（点検できなかった Markdown のキーを返す）。"""
    cached = session.checks.results.get(key)
    # 同じ入力の検査の結果がある（適用し直しの周回）: 検査を再び起動しない
    if cached is not None:
        violations, unchecked = list(cached[0]), list(cached[1])
    # スクリプトを使用しない検査に違反が無い: スクリプトと mdmark の点検は、全ての操作の後に並べて起動する
    elif session.checks.deferring and not (
        checker.check_rules(session.target, document, new=new) or flow_violations()
    ):
        pending = PendingCheck(key=key, document=document, previous=previous, unchecked=[])
        session.checks.pending.append(pending)
        return pending.unchecked
    else:
        violations, unchecked = _check_document(
            session, checker, document, key, flow_violations, new=new, previous=previous
        )
    if violations:
        # スキーマの違反に、違反した項目のスキーマの説明を添える
        schema = checker.store.row_schema(session.target, document.kind)
        hinted: list[Violation] = [
            *attach_schema_hints(violations, schema=schema, data=document.data)
        ]
        raise ValidationFailedError(
            message=f"検査に通らない操作があります: {len(hinted)} 件", violations=hinted
        )
    return unchecked


def _check_document(
    session: WriteSession,
    checker: DocumentChecker,
    document: Document,
    key: str,
    flow_violations: Callable[[], list[Violation]],
    *,
    new: bool,
    previous: YamlMapping | None,
) -> tuple[list[Violation], list[UncheckedKey]]:
    """文書を検査し、変えた Markdown の値を点検して、結果を作業状態に記録する。"""
    # `input: documents` の行は、操作の適用が全ての操作の後にまとめて実行する
    violations = [
        *checker.check(
            session.target,
            document,
            on="write",
            new=new,
            deadline=session.deadline,
            defer_batch=True,
        ),
        *flow_violations(),
    ]
    unchecked: list[UncheckedKey] = []
    # 検査に通った文書だけ、変えた Markdown の値を mdmark の点検に通す
    if not violations:
        markdown = checker.check_markdown(
            session.target,
            document,
            previous=previous,
            stopped=session.checks.markdown_stopped,
            deadline=session.deadline,
        )
        session.checks.markdown_stopped = markdown.stopped
        violations = markdown.violations
        unchecked = markdown.unchecked
    session.checks.results[key] = (list(violations), list(unchecked))
    return violations, unchecked


def _document_entries(
    text: str, original: str | None, table: DocumentTable, document: Document
) -> list[ItemPath]:
    """値の無いフローのエントリを、文書からのパスで返す（書き込む前の文字列の分も含める）。"""
    # `records` の文書: 書き換える要素の配下だけを、要素からのパスで見る
    prefix: ItemPath = ()
    if table.records is not None and document.record_index is not None:
        prefix = (*table.records.split("."), document.record_index)
    paths = _entry_paths(text, prefix, document.path)
    # 書き込む前の文字列で見つけた分かれたキー: 書き出しで `: null` が付くため、文書に残るものを加える
    if original is not None:
        paths += [
            path
            for path in _entry_paths(original, prefix, document.path)
            if _has_item(document.data, path)
        ]
    return paths


def _flow_violations(paths: list[ItemPath]) -> list[Violation]:
    """値の無いフローのエントリのパスを、パスごとに 1 件の違反にする。"""
    return [
        Violation(
            path=_item_path_text(path),
            rule="フロー形式のマッピングの中で、引用符なしの文字列が `,` で分かれています",
            fix="直前のエントリの値を `,` の後ろまで含めて引用符で囲む",
        )
        for path in dict.fromkeys(paths)
    ]


def _worktree_text(session: WriteSession, path: str) -> str | None:
    """この呼び出しの前の作業ツリーのファイルの文字列（無ければ `None`）。"""
    absolute = session.target.base / path
    return absolute.read_text(encoding="utf-8") if absolute.is_file() else None


def _entry_paths(text: str, prefix: ItemPath, file: str) -> list[ItemPath]:
    """値の無いフローのエントリのうち `prefix` の配下のものを、`prefix` からのパスで返す。"""
    # 括弧が無い文字列はフロー形式を持たない: 構文を解析しない
    if "{" not in text and "[" not in text:
        return []
    return [
        entry.path[len(prefix) :]
        for entry in flow_entries_without_value(text, file=file)
        if entry.path[: len(prefix)] == prefix
    ]


def _has_item(data: object, path: ItemPath) -> bool:
    """文書の値に、項目のパスが指す項目があるかを返す。"""
    current = data
    for part in path:
        # 添字: 配列の範囲の中か / キー: 辞書にあるか
        if isinstance(part, int):
            if not is_list(current) or part >= len(current):
                return False
            current = current[part]
        elif is_dict(current) and part in current:
            current = current[part]
        else:
            return False
    return True


def _item_path_text(path: ItemPath) -> str:
    """項目のパスを、キーは `.`、添字は `[{n}]` でつないだ文字列にする。"""
    text = ""
    for part in path:
        # 添字: `[{n}]` を続ける / キー: `.` でつなぐ（先頭は `.` を付けない）
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else part)
    return text
