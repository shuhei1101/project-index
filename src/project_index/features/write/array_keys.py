"""書き込みの操作の配列のキーの展開。"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, cast

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import (
    set_field,
)
from project_index.features.write.array_elements import (
    any_depth_violations,
    apply_all_key,
    apply_selected_key,
    array_keys,
    name_violations,
)
from project_index.features.write.operations import (
    CreateOp,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    UpdateOp,
    given_keys,
)
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.sources.types import DocumentTable
    from project_index.features.write.operations import Operation
    from project_index.features.write.types import SkippedOperation
    from project_index.shared.json_types import YamlMapping, YamlObject


def _original(
    operation: Operation, current: YamlMapping | None, array: str
) -> list[dict[object, object]]:
    """書き戻す前の配列の複製（`update` は今の内容、`create`・`replace` は `data` の列名の値）。"""
    source = current if isinstance(operation, UpdateOp) else given_keys(operation).data
    value = get_field(source, array) if source is not None else None
    if not is_list(value):
        return []
    elements = [item for item in value if is_dict(item)]
    if len(elements) != len(value):
        return []
    return copy.deepcopy(elements)


def _raise_if(violations: list[Violation]) -> None:
    """違反があれば `InvalidArgumentError` を送る。"""
    if violations:
        raise InvalidArgumentError(
            message=f"引数が正しくありません: {len(violations)} 件", violations=violations
        )


def expand_array_keys[O: (CreateOp | UpdateOp | ReplaceOp | RenameOp | ReplaceTextOp)](
    operation: O,
    table: DocumentTable,
    current: YamlMapping | None,
    *,
    index: int,
    skipped: list[SkippedOperation] | None = None,
) -> O:
    """列名が `[]`・`[{キー}]` を含む共通のキーへの操作を、オブジェクトの配列の列の置き換えにした操作を返す。"""
    # どの深さの列もまとめるキーは、書き込む場所を 1 つに決められない
    keys = given_keys(operation)
    _raise_if(any_depth_violations(keys, table.metadata, index=index))
    # 集めない呼び出しも同じ手順で当て、集めた並びを捨てる
    collected_skips: list[SkippedOperation] = skipped if skipped is not None else []
    all_keys, selected_keys = array_keys(table.metadata)
    collected = set(all_keys) | set(selected_keys)
    if not collected:
        return operation
    data = keys.data
    used = (
        set(keys.set) | set(keys.add_to) | set(keys.remove_from) | set(keys.unset) | set(data)
    ) & collected
    # 集めたキーの値が名前（文字列）の配列でなければ、操作を当てる前に違反にする
    _raise_if(name_violations(keys, data, collected, index=index))
    arrays: dict[str, list[dict[object, object]]] = {}
    unset_arrays: set[str] = set()
    for key in sorted(used & set(all_keys), key=list(all_keys).index):
        array, item = all_keys[key]
        elements = arrays.get(array, _original(operation, current, array))
        arrays[array], removed = apply_all_key(elements, item, key, keys, data, collected_skips)
        if removed:
            unset_arrays.add(array)
    violations: list[Violation] = []
    for key in sorted(used & set(selected_keys), key=list(selected_keys).index):
        array, flag, item = selected_keys[key]
        elements = arrays.setdefault(array, _original(operation, current, array))
        label = next(
            (name for name, (other, _) in all_keys.items() if other == array),
            f"{array}[].{item}",
        )
        violations.extend(
            apply_selected_key(
                elements,
                (flag, item),
                key,
                keys,
                data,
                label=label,
                index=index,
                skipped=collected_skips,
            )
        )
    _raise_if(violations)
    if not arrays:
        return operation
    return operation.model_copy(
        update=_array_update(operation, data, collected, arrays, unset_arrays)
    )


def _array_update(
    operation: Operation,
    data: YamlMapping,
    collected: set[str],
    arrays: dict[str, list[dict[object, object]]],
    unset_arrays: set[str],
) -> dict[str, object]:
    """集めたキーを除いた操作に、書き戻した配列の列の置き換えを足した更新を作る。"""
    keys = given_keys(operation)
    update_set = _without(keys.set, collected)
    unset = [k for k in keys.unset if k not in collected]
    update: dict[str, object] = {
        "set": update_set,
        "add_to": _without(keys.add_to, collected),
        "remove_from": _without(keys.remove_from, collected),
        "unset": unset,
    }
    kept = {array: elements for array, elements in arrays.items() if array not in unset_arrays}
    # update は列の置き換えか削除、create・replace は data へ書き戻す
    if isinstance(operation, UpdateOp):
        unset.extend(array for array in arrays if array in unset_arrays)
        update_set.update(cast("YamlObject", kept))  # 書き戻す配列の要素は、文書の YAML の辞書
        return update
    rebuilt = copy.deepcopy(_without(data, collected))
    for array, elements in kept.items():
        set_field(rebuilt, array, elements)
    update["data"] = rebuilt
    return update


def _without[V](values: Mapping[str, V], keys: set[str]) -> dict[str, V]:
    """`keys` のキーを除いた辞書を返す。"""
    return {key: value for key, value in values.items() if key not in keys}
