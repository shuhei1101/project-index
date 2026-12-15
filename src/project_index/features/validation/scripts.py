"""`validators[]` の入力の組み立てと出力の解釈。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from project_index.shared.errors import Violation
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.documents.types import Document

ROOT_PATH = "$"


def parse_validator_output(stdout: str, *, validator_id: str) -> list[Violation]:
    """`validators[]` の標準出力の JSON を違反の並びにする。"""
    text = stdout.strip()
    if not text:
        return []
    items = _parse_items(text)
    if items is None:
        return [_invalid_output(validator_id)]
    return [_violation(item, validator_id) for item in items]


def batch_validator_input(documents: Sequence[Document]) -> str:
    """`input: documents` の `validators[]` の標準入力に指定する、文書の配列の JSON を作る。"""
    items = [
        {"id": document.id, "kind": document.kind, "body": document.body} for document in documents
    ]
    return json.dumps(items, ensure_ascii=False)


def parse_batch_validator_output(
    stdout: str, *, validator_id: str, count: int
) -> list[list[Violation]]:
    """`input: documents` の `validators[]` の標準出力の JSON を、文書ごとの違反の並びにする。"""
    found: list[list[Violation]] = [[] for _ in range(count)]
    text = stdout.strip()
    if not text:
        return found
    items = _parse_items(text)
    if items is None:
        return [[_invalid_output(validator_id)] for _ in range(count)]
    for item in items:
        violation = _violation(item, validator_id)
        position = _position(item, count)
        # 文書を指さない違反: まとめた全ての文書の違反にする
        if position is None:
            for violations in found:
                violations.append(violation)
        else:
            found[position].append(violation)
    return found


def _parse_items(text: str) -> list[object] | None:
    """標準出力を JSON の配列として解釈する（配列でない・解釈できないときは `None`）。"""
    try:
        items: object = json.loads(text)
    except json.JSONDecodeError:
        return None
    return list(items) if is_list(items) else None


def _invalid_output(validator_id: str) -> Violation:
    return Violation(path=ROOT_PATH, rule=f"{validator_id}: 出力が違反の配列の JSON ではありません")


def _violation(item: object, validator_id: str) -> Violation:
    """出力の配列の要素 1 件を違反にする。"""
    prefix = f"{validator_id}: "
    if not is_dict(item):
        return Violation(path=ROOT_PATH, rule=f"{prefix}{item}")
    rule = item.get("rule") or item.get("message") or ""
    return Violation(
        path=str(item.get("path") or ROOT_PATH),
        rule=f"{prefix}{rule}",
        fix=str(item.get("fix") or ""),
    )


def _position(item: object, count: int) -> int | None:
    """要素の `index` が 0 以上 `count` 未満の整数なら、その位置を返す。"""
    if not is_dict(item):
        return None
    index = item.get("index")
    # bool は int の派生のため除外する
    if isinstance(index, bool) or not isinstance(index, int):
        return None
    return index if 0 <= index < count else None
