"""書き込みの操作のキーの、種類の列名への変換。"""

from __future__ import annotations

import copy
import re
from typing import TYPE_CHECKING

from project_index.features.documents.field_write import (
    set_field,
)
from project_index.features.write.array_elements import (
    array_keys,
)
from project_index.features.write.operations import (
    CreateOp,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    UpdateOp,
    given_keys,
)
from project_index.features.write.types import SkippedOperation
from project_index.shared.errors import InvalidArgumentError, Violation

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from project_index.features.sources.types import DocumentTable
    from project_index.features.write.operations import Operation
    from project_index.shared.json_types import YamlMapping, YamlObject


HEAD_PATTERN = re.compile(r"^([^.\[\]]+)(.*)$")


def _to_column(path: str, metadata: Mapping[str, str]) -> str:
    """項目のパスの先頭のキーが共通のキーなら、列名のパスに置き換える。"""
    matched = HEAD_PATTERN.match(path)
    if matched is None or matched.group(1) not in metadata:
        return path
    return metadata[matched.group(1)] + matched.group(2)


def _check_overlap(
    paths: Iterable[str], metadata: Mapping[str, str], *, item: str, index: int
) -> None:
    """共通のキーと、その列名を同じ項目に両方渡していないかを確かめる。"""
    given = list(paths)
    violations = [
        Violation(
            path=f"operations[{index}].{item}.{path}",
            rule=f"{path} と {_to_column(path, metadata)} は同じ列を指します",
            fix="どちらか 1 つだけを指定してください",
        )
        for path in given
        if (column := _to_column(path, metadata)) != path and column in given
    ]
    if violations:
        raise InvalidArgumentError(
            message=f"引数が正しくありません: {len(violations)} 件", violations=violations
        )


def to_columns[O: (CreateOp | UpdateOp | ReplaceOp | RenameOp | ReplaceTextOp)](
    operation: O, table: DocumentTable, *, index: int
) -> O:
    """操作のキーのうち、種類の行の `metadata` に書いた共通のキーを列名へ読み替えた操作を返す。"""
    # 配列の要素を指す列名は、オブジェクトの配列への書き戻しで読み替え済み
    metadata = {key: column for key, column in table.metadata.items() if "[" not in column}
    if not metadata:
        return operation
    if isinstance(operation, UpdateOp):
        return _update_to_columns(operation, metadata, index=index)
    if isinstance(operation, CreateOp | ReplaceOp) and operation.data is not None:
        _check_overlap(operation.data, metadata, item="data", index=index)
        return operation.model_copy(update={"data": _data_to_columns(operation.data, metadata)})
    return operation


def _update_to_columns(operation: UpdateOp, metadata: Mapping[str, str], *, index: int) -> UpdateOp:
    """`update` の操作のキーの共通のキーを列名へ読み替えた操作を返す。"""
    for item in ("set", "add_to", "remove_from"):
        _check_overlap(getattr(operation, item), metadata, item=item, index=index)
    _check_overlap(operation.unset, metadata, item="unset", index=index)
    update: dict[str, object] = {
        "set": {_to_column(path, metadata): value for path, value in operation.set.items()},
        "add_to": {_to_column(path, metadata): value for path, value in operation.add_to.items()},
        "remove_from": {
            _to_column(path, metadata): value for path, value in operation.remove_from.items()
        },
        "unset": [_to_column(path, metadata) for path in operation.unset],
        "text_edits": [
            edit.model_copy(update={"field": _to_column(edit.field, metadata)})
            for edit in operation.text_edits
        ],
    }
    return operation.model_copy(update=update)


def _data_to_columns(data: YamlMapping, metadata: Mapping[str, str]) -> YamlObject:
    """`data` の共通のキーを列名のパスへ書き直した内容を返す。"""
    result: YamlObject = {}
    for key, value in data.items():
        if key in metadata:
            set_field(result, metadata[key], copy.deepcopy(value))
        else:
            result[key] = copy.deepcopy(value)
    return result


def to_given_keys(
    skipped: Sequence[SkippedOperation], given: Operation, table: DocumentTable
) -> list[SkippedOperation]:
    """『操作を当てる』が集めた項目のパスを、列名への読み替えの前に指定したキーへ戻す。"""
    plain = {key: column for key, column in table.metadata.items() if "[" not in column}
    # オブジェクトの配列への書き戻しが `unset` に足すのは、全ての要素のキーの配列の列名だけ
    all_keys, _ = array_keys(table.metadata)
    array_of = {key: array for key, (array, _) in all_keys.items()}
    result: list[SkippedOperation] = []
    for item in skipped:
        where, _, rest = item.path.partition(".")
        keys = given_keys(given).unset if where == "unset" else list(given_keys(given).remove_from)
        original = next(
            (key for key in keys if _to_column(key, plain) == rest or array_of.get(key) == rest),
            rest,
        )
        result.append(SkippedOperation(path=f"{where}.{original}", reason=item.reason))
    return result
