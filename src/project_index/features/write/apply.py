"""項目の操作を当てる。"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, cast

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import (
    delete_field,
    resolve_array,
    set_field,
    set_field_at,
)
from project_index.features.documents.ref_paths import (
    REF_PATH_PREFIX,
    array_x_key,
    resolve_ref_path,
)
from project_index.features.write.array_elements import (
    missing_element,
)
from project_index.features.write.operations import (
    CreateOp,
    ReplaceOp,
    given_keys,
)
from project_index.features.write.text_edits import (
    BODY_KEY,
    apply_text_edits,
    operation_violation,
    value_at,
)
from project_index.features.write.types import SkippedOperation
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from project_index.features.write.operations import Operation
    from project_index.shared.json_types import YamlMapping, YamlObject, YamlValue


def _merge(target: dict[object, object], value: dict[object, object]) -> None:
    """オブジェクトは今の値へ再帰でマージし、配列とスカラーは置き換える。"""
    for key, item in value.items():
        existing = target.get(key)
        if is_dict(item) and is_dict(existing):
            _merge(existing, item)
        else:
            target[key] = copy.deepcopy(item)


def _set(content: YamlObject, path: str, value: object, schema: YamlMapping | None) -> None:
    """項目のパスへ値を入れる（オブジェクトなら今の値へマージする）。"""
    # `#` で始まらない項目のパス: 今までどおり項目のパスで読み書きする（途中の項目は作る）
    if not path.startswith(REF_PATH_PREFIX):
        existing = get_field(content, path)
        if is_dict(value) and is_dict(existing):
            _merge(existing, value)
        else:
            set_field(content, path, copy.deepcopy(value))
        return
    # `#` で始まる項目のパス: x-key の値で要素を指して解く（最後の辞書のキーだけは無くてよい）
    tokens = resolve_ref_path(
        content, schema or {}, path[len(REF_PATH_PREFIX) :], missing_last=True
    )
    found, existing = _find_at(content, tokens)
    # 最後のキーがあり、今の値と入れる値がどちらもオブジェクト: 今の値へマージする
    if found and is_dict(value) and is_dict(existing):
        _merge(existing, value)
    else:
        # 最後のキーが無い（追加）か、配列・値への置き換え
        set_field_at(content, tokens, copy.deepcopy(value))


def _find_at(content: YamlMapping, tokens: list[str | int]) -> tuple[bool, object]:
    """解いた並びで指した値を返す。最後のキーが無ければ `(False, None)` を返す。"""
    parent = value_at(content, tokens[:-1])
    last = tokens[-1]
    # 最後が位置: 解いた並びの要素は必ずある
    if isinstance(last, int):
        return True, cast("list[object]", parent)[last]
    # 最後がキー: 辞書にそのキーがあるかで分ける
    if is_dict(parent) and last in parent:
        return True, parent[last]
    return False, None


MISSING_FIELD = "項目がありません"


def apply_operation(
    current: YamlMapping | None,
    operation: Operation,
    *,
    schema: YamlMapping | None = None,
    skipped: list[SkippedOperation] | None = None,
) -> YamlObject:
    """文書の内容に 1 件の操作を当てた新しい内容を返す。

    `skipped` があれば、何もしなかった `unset` の要素・`remove_from` のキーを末尾へ足す。
    """
    # 集めない呼び出しも同じ手順で当て、集めた並びを捨てる
    collected: list[SkippedOperation] = skipped if skipped is not None else []
    # 本文は要素に当てない（本文の適用が当てる）
    if isinstance(operation, CreateOp | ReplaceOp):
        data = {key: value for key, value in (operation.data or {}).items() if key != BODY_KEY}
        return copy.deepcopy(data)
    given = given_keys(operation)
    # 往復編集の内容（CommentedMap）は型を保ったまま複製する
    content = cast("YamlObject", copy.deepcopy(current if current is not None else {}))
    violations: list[Violation] = []
    for path, value in given.set.items():
        if path == BODY_KEY:
            continue
        try:
            _set(content, path, value, schema)
        except InvalidArgumentError as error:
            violations.extend(
                operation_violation(f"set.{path}", violation.rule) for violation in error.violations
            )
    violations.extend(_unset(content, given.unset, schema, collected))
    # 同じ配列の要素を削除してから追加する（違反は add_to・remove_from の順に並べる）
    removed = _remove_from(content, given.remove_from, schema, collected)
    violations.extend(_add_to(content, given.add_to, schema))
    violations.extend(removed)
    violations.extend(apply_text_edits(content, given.text_edits, schema))
    if violations:
        raise InvalidArgumentError(message="操作を適用できません", violations=violations)
    return content


def _unset(
    content: YamlObject,
    unset: Iterable[str],
    schema: YamlMapping | None,
    skipped: list[SkippedOperation],
) -> list[Violation]:
    """項目を削除する（無い項目は飛ばして `skipped` に足す）。"""
    violations: list[Violation] = []
    for path in unset:
        try:
            if not delete_field(content, path, schema=schema):
                skipped.append(SkippedOperation(path=f"unset.{path}", reason=MISSING_FIELD))
        except InvalidArgumentError as error:
            # 要素の選び方を含む・`#` で始まるパスを解けない: 理由を `unset.{要素}` の違反にする
            violations.extend(
                operation_violation(f"unset.{path}", item.rule) for item in error.violations
            )
    return violations


def _add_to(
    content: YamlObject, add_to: Mapping[str, list[YamlValue]], schema: YamlMapping | None
) -> list[Violation]:
    """配列の項目へ値を追加する（`#` で始まらないキーの項目が無ければ空の配列を作る）。"""
    violations: list[Violation] = []
    for path, values in add_to.items():
        try:
            existing = resolve_array(content, schema or {}, path, create=True)
        except InvalidArgumentError as error:
            violations.extend(
                operation_violation(f"add_to.{path}", item.rule) for item in error.violations
            )
            continue
        if not is_list(existing):
            violations.append(
                operation_violation(f"add_to.{path}", "配列ではない項目へは追加できません")
            )
            continue
        existing.extend(copy.deepcopy(item) for item in values)
    return violations


def _remove_from(
    content: YamlObject,
    remove_from: Mapping[str, list[YamlValue]],
    schema: YamlMapping | None,
    skipped: list[SkippedOperation],
) -> list[Violation]:
    """配列の項目から値を削除する（項目が無ければ何もせず `skipped` に足す）。"""
    violations: list[Violation] = []
    for path, values in remove_from.items():
        try:
            existing = resolve_array(content, schema or {}, path, create=False)
            key = array_x_key(content, schema or {}, path)
        except InvalidArgumentError as error:
            violations.extend(
                operation_violation(f"remove_from.{path}", item.rule) for item in error.violations
            )
            continue
        if existing is None:
            skipped.append(SkippedOperation(path=f"remove_from.{path}", reason=MISSING_FIELD))
            continue
        if not is_list(existing):
            violations.append(
                operation_violation(f"remove_from.{path}", "配列ではない項目からは削除できません")
            )
            continue
        violations.extend(_remove_values(existing, values, key, path, skipped))
    return violations


def _remove_values(
    existing: list[object],
    values: list[YamlValue],
    key: str | None,
    path: str,
    skipped: list[SkippedOperation],
) -> list[Violation]:
    """1 つの配列から `remove_from` の値の要素を除き、削除する要素が無い値の違反を返す。"""
    # x-key を持たない配列: 渡した値と等しい要素を除く（該当しない値は `skipped` に足す）
    if key is None:
        skipped.extend(
            SkippedOperation(path=f"remove_from.{path}", reason=missing_element(value))
            for value in values
            if value not in existing
        )
        existing[:] = [item for item in existing if item not in values]
        return []
    # x-key を持つ配列: 除く前の配列で、値ごとに削除する要素が有るかを確かめる
    missing = [
        value for value in values if not any(_matches(item, value, key) for item in existing)
    ]
    if missing:
        # 削除する要素が無い値がある: 値ごとの違反にして、この配列は除かない
        return [
            operation_violation(f"remove_from.{path}", f"{path} に {value!r} の要素がありません")
            for value in missing
        ]
    existing[:] = [
        item for item in existing if not any(_matches(item, value, key) for value in values)
    ]
    return []


def _matches(item: object, value: object, key: str) -> bool:
    """`x-key` を持つ配列の要素が、`remove_from` の値の削除する要素かを返す。"""
    # オブジェクトの値: 要素そのものと等しいか
    if is_dict(value):
        return item == value
    # オブジェクトでない値: 要素の x-key のキーの値と等しいか
    return is_dict(item) and key in item and item[key] == value
