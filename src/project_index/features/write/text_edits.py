"""本文と文字列の項目の一部の置き換え。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import (
    set_field,
    set_field_at,
)
from project_index.features.documents.ref_paths import (
    REF_PATH_PREFIX,
    resolve_ref_path,
)
from project_index.features.write.operations import (
    CreateOp,
    ReplaceOp,
    TextEdit,
    given_keys,
)
from project_index.shared.errors import InvalidArgumentError, Violation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from project_index.features.write.operations import Operation
    from project_index.shared.json_types import YamlMapping, YamlObject

# 本文のファイルの内容を受けるキー（`data`・`set` のキーと `text_edits[].field`）
BODY_KEY = "@body"


# `text_edits[].field` が文字列の項目を指せないときの、項目のパスの指し方の案内
TEXT_EDIT_FIELD_FIX = (
    "通る配列が全て x-key を持つときは `#` で始めて x-key の値で指し（`#functions[save].process`）、"
    "x-key を持たない配列を 1 つでも通るときは `#` を付けずに全ての配列を位置で指してください"
    "（`flows[35].expected[2]`）。"
    "配列・オブジェクトそのものは text_edits ではなく `set`・`add_to`・`remove_from` で書き換えてください"
)


def operation_violation(path: str, rule: str, fix: str = "") -> Violation:
    """操作を当てられない違反 1 件を作る。"""
    return Violation(path=path, rule=rule, fix=fix)


def apply_text_edits(
    content: YamlObject, edits: list[TextEdit], schema: YamlMapping | None
) -> list[Violation]:
    """文字列の項目の一部を置き換える。"""
    violations: list[Violation] = []
    for index, edit in enumerate(edits):
        if edit.field == BODY_KEY:
            continue
        prefix = f"text_edits[{index}]"
        try:
            text, write = _edit_target(content, edit.field, schema)
        except InvalidArgumentError as error:
            # 項目のパスを解けない: 理由はそのままに、指し方の案内を添える
            violations.extend(
                operation_violation(f"{prefix}.field", item.rule, TEXT_EDIT_FIELD_FIX)
                for item in error.violations
            )
            continue
        # 指した値が文字列でない（配列・オブジェクト・無い項目）: 指し方の案内を添える
        if not isinstance(text, str):
            violations.append(
                operation_violation(
                    f"{prefix}.field", "文字列ではない項目は置き換えられません", TEXT_EDIT_FIELD_FIX
                )
            )
            continue
        mismatch = _old_violation(text, edit, prefix)
        if mismatch is not None:
            violations.append(mismatch)
            continue
        write(text.replace(edit.old, edit.new))
    return violations


def _old_violation(text: str, edit: TextEdit, prefix: str) -> Violation | None:
    """`old` の一致が置き換える箇所を決められない場合の違反を返す。"""
    count = text.count(edit.old) if edit.old else 0
    # 一致が無いか、replace_all を付けずに複数に一致した: 置き換える箇所が決まらない
    if count == 0 or (count > 1 and not edit.replace_all):
        return operation_violation(
            f"{prefix}.old",
            f"old の一致が {count} か所です",
            f"一致が 1 か所になるよう前後の文字を含めるか、replace_all を true にしてください"
            f"（一致 {count} 件）",
        )
    return None


def _edit_target(
    content: YamlObject, field: str, schema: YamlMapping | None
) -> tuple[object, Callable[[str], None]]:
    """置き換える項目の今の値と、新しい値を書く関数を返す。"""
    # `#` で始まらない項目のパスは、今までどおり項目のパスで読み書きする
    if not field.startswith(REF_PATH_PREFIX):
        return get_field(content, field), lambda text: set_field(content, field, text)
    tokens = resolve_ref_path(content, schema or {}, field[len(REF_PATH_PREFIX) :])
    return value_at(content, tokens), lambda text: set_field_at(content, tokens, text)


def value_at(content: YamlMapping, tokens: list[str | int]) -> object:
    """解いた並びで指した値を返す（解いた並びは必ずたどれる）。"""
    current: object = content
    for token in tokens:
        current = cast("Mapping[str | int, object]", current)[token]  # 辞書か配列
    return current


def apply_body(current_body: str | None, operation: Operation, *, index: int) -> str | None:
    """操作の `@body` を本文に当てて、新しい本文を返す（本文を変えない操作は `None`）。"""
    keys = given_keys(operation)
    item, given = (
        ("data", keys.data) if isinstance(operation, CreateOp | ReplaceOp) else ("set", keys.set)
    )
    if BODY_KEY in given and not isinstance(given[BODY_KEY], str):
        raise InvalidArgumentError(
            message="操作を適用できません",
            violations=[
                operation_violation(
                    f"operations[{index}].{item}.{BODY_KEY}",
                    f"{BODY_KEY} は文字列で指定します",
                    "本文の全体を文字列で指定してください",
                )
            ],
        )
    if item == "data":  # `@body` の値は、上で文字列であることを確かめた
        return cast("str | None", given.get(BODY_KEY))
    edits = [(n, edit) for n, edit in enumerate(keys.text_edits) if edit.field == BODY_KEY]
    if BODY_KEY not in given and not edits:
        return None
    return _edit_body(cast("str", given.get(BODY_KEY, current_body or "")), edits, index=index)


def _edit_body(body: str, edits: list[tuple[int, TextEdit]], *, index: int) -> str:
    """本文に `text_edits` を順に当てる（一致の判定は項目の `text_edits` と同じ）。"""
    violations: list[Violation] = []
    for n, edit in edits:
        count = body.count(edit.old) if edit.old else 0
        # 一致が無いか、replace_all を付けずに複数に一致した: 置き換える箇所が決まらない
        if count == 0 or (count > 1 and not edit.replace_all):
            violations.append(
                operation_violation(
                    f"operations[{index}].text_edits[{n}].old",
                    f"old の一致が {count} か所です",
                    f"一致が 1 か所になるよう前後の文字を含めるか、replace_all を true にしてください"
                    f"（一致 {count} 件）",
                )
            )
            continue
        body = body.replace(edit.old, edit.new)
    if violations:
        raise InvalidArgumentError(message="操作を適用できません", violations=violations)
    return body
