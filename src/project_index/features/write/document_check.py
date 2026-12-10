"""書き換えた文書の検査と、通ったときの記録。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.write.hints import attach_schema_hints
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
)
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import (
    ItemPath,
    flow_entries_without_value,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.documents.types import Document
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.validation.markdown import UncheckedKey
    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping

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
        raise ValidationFailedError(
            message="検査に通らない操作があります: 1 件",
            violations=[Violation(path="$", rule="文書として読み込めません")],
        )
    document = new_document(documents, index, doc_id)
    violations = [
        *checker.check(session.target, document, on="write", new=new, deadline=session.deadline),
        *_flow_violations(text, _worktree_text(session, path), table, document),
    ]
    unchecked: list[UncheckedKey] = []
    # 検査に通った文書だけ、変えた Markdown の値を mdmark の点検に通す
    if not violations:
        markdown = checker.check_markdown(
            session.target,
            document,
            previous=previous,
            stopped=session.markdown_stopped,
            deadline=session.deadline,
        )
        session.markdown_stopped = markdown.stopped
        violations = markdown.violations
        unchecked = markdown.unchecked
    if violations:
        # スキーマの違反に、違反した項目のスキーマの説明を添える
        schema = checker.store.row_schema(session.target, document.kind)
        hinted: list[Violation] = [
            *attach_schema_hints(violations, schema=schema, data=document.data)
        ]
        raise ValidationFailedError(
            message=f"検査に通らない操作があります: {len(hinted)} 件", violations=hinted
        )
    session.bodies.update(bodies or {})
    session.commit(path, text, table)
    return document, unchecked


def _flow_violations(
    text: str, original: str | None, table: DocumentTable, document: Document
) -> list[Violation]:
    """値の無いフローのエントリを、文書からのパスの違反にする（書き込む前の文字列の分も含める）。"""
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
