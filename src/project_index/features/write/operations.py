"""`write_docs` の操作の `op` ごとのモデルと、件数と `op` ごとの必須のキーの確認。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field

from project_index.features.search.types import Condition, Group
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.json_types import YamlMapping, YamlObject, YamlValue

OPERATIONS_MAX = 50
# 文字列の代わりに、その文字列を内容に持つファイルのパスを指定するキー
TEXT_FILE_KEY = "@file"


class TextFile(BaseModel):
    """文字列の代わりに指定する、その文字列を内容に持つファイル。"""

    model_config = ConfigDict(extra="forbid")

    # 作業場所からの相対パスか絶対パス
    path: str = Field(alias=TEXT_FILE_KEY, min_length=1)


class TextEdit(BaseModel):
    """文字列の項目の一部を置き換える操作。"""

    model_config = ConfigDict(extra="forbid")

    field: str
    old: str
    new: str
    replace_all: bool = False


class CreateOp(BaseModel):
    """`op` が `create` の `operations` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["create"]
    kind: str | None = None
    id: str | None = None
    data: YamlObject | None = None
    new_path: str | None = None


class TextEditInput(BaseModel):
    """`new` をファイルでも受ける `TextEdit`。"""

    model_config = ConfigDict(extra="forbid")

    field: str
    old: str
    new: str | TextFile
    replace_all: bool = False


class UpdateFields(BaseModel):
    """`UpdateOp` と `UpdateOpInput` に共通の項目。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["update"]
    id: str | None = None
    expected_version: str | dict[str, str] | None = None
    set: YamlObject = Field(default_factory=dict[str, YamlValue])
    unset: list[str] = Field(default_factory=list[str])
    add_to: dict[str, list[YamlValue]] = Field(default_factory=dict[str, list[YamlValue]])
    remove_from: dict[str, list[YamlValue]] = Field(default_factory=dict[str, list[YamlValue]])


class UpdateOp(UpdateFields):
    """`op` が `update` の `operations` の 1 件。"""

    text_edits: list[TextEdit] = Field(default_factory=list[TextEdit])


class UpdateOpInput(UpdateFields):
    """`text_edits[].new` をファイルでも受ける `UpdateOp`。"""

    text_edits: list[TextEditInput] = Field(default_factory=list[TextEditInput])


class ReplaceFields(BaseModel):
    """`ReplaceOp` と `ReplaceOpInput` に共通の項目。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["replace"]
    id: str | None = None
    expected_version: str | dict[str, str] | None = None
    data: YamlObject | None = None


class ReplaceOp(ReplaceFields):
    """`op` が `replace` の `operations` の 1 件。"""

    # YAML の文書のファイルの内容の文字列（`data` の代わりに受け、その文字列のまま書き込む）
    content: str | None = None


class ReplaceOpInput(ReplaceFields):
    """`content` をファイルでも受ける `ReplaceOp`。"""

    content: str | TextFile | None = None


class RenameOp(BaseModel):
    """`op` が `rename` の `operations` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["rename"]
    id: str | None = None
    expected_version: str | dict[str, str] | None = None
    new_id: str | None = None
    new_path: str | None = None


class ReplaceTextOp(BaseModel):
    """`op` が `replace_text` の `operations` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["replace_text"]
    filter: Condition | Group | None = None
    old: str | None = None
    new: str | None = None
    fields: list[str] | None = None


type Operation = Annotated[
    CreateOp | UpdateOp | ReplaceOp | RenameOp | ReplaceTextOp, Field(discriminator="op")
]
# 文書の MCP の `write_docs` が受ける操作（`data`・`set`・`add_to` の中のファイルは、値の中のオブジェクトとして受ける）
type OperationInput = Annotated[
    CreateOp | UpdateOpInput | ReplaceOpInput | RenameOp | ReplaceTextOp, Field(discriminator="op")
]


def invalid_argument(violations: list[Violation]) -> InvalidArgumentError:
    """引数の違反を `InvalidArgumentError` にする。"""
    return InvalidArgumentError(
        message=f"引数が正しくありません: {len(violations)} 件", violations=violations
    )


def check_operations(
    operations: Sequence[Operation | OperationInput], *, maximum: int = OPERATIONS_MAX
) -> None:
    """件数と `op` ごとの必須のキーを確認する。"""
    if not 1 <= len(operations) <= maximum:
        raise invalid_argument(
            [
                Violation(
                    path="operations",
                    rule=f"1〜{maximum} 件にしてください（今: {len(operations)} 件）",
                    fix="操作を分けて呼んでください",
                )
            ]
        )
    violations: list[Violation] = []
    for index, operation in enumerate(operations):
        violations += _operation_violations(index, operation)
    if violations:
        raise invalid_argument(violations)


def _operation_violations(index: int, operation: Operation | OperationInput) -> list[Violation]:
    """操作 1 件の必須のキーの違反を集める。"""
    prefix = f"operations[{index}]"
    match operation:
        case CreateOp():
            required = {"kind": operation.kind, "data": operation.data}
        case UpdateOp() | UpdateOpInput():
            required = {"id": operation.id, "expected_version": operation.expected_version}
        case ReplaceOp() | ReplaceOpInput():
            required = {"id": operation.id, "expected_version": operation.expected_version}
        case RenameOp():
            required = {"id": operation.id, "expected_version": operation.expected_version}
        case ReplaceTextOp():
            required = {"filter": operation.filter, "old": operation.old, "new": operation.new}
        case _:
            assert_never(operation)
    violations = [
        Violation(path=f"{prefix}.{name}", rule=f"{operation.op} には {name} が要ります")
        for name, value in required.items()
        if value is None
    ]
    if isinstance(operation, RenameOp) and operation.new_id is None and operation.new_path is None:
        violations.append(
            Violation(
                path=f"{prefix}.new_id",
                rule="rename には new_id か new_path が要ります",
                fix="改名後の ID（new_id）かパス（new_path）を指定してください",
            )
        )
    if isinstance(operation, ReplaceOp | ReplaceOpInput):
        violations += _replace_violations(prefix, operation)
    if isinstance(operation, ReplaceTextOp) and operation.old == "":
        violations.append(
            Violation(
                path=f"{prefix}.old",
                rule="old は空にできません",
                fix="置換する前の文字列を指定してください",
            )
        )
    return violations


def _replace_violations(prefix: str, operation: ReplaceOp | ReplaceOpInput) -> list[Violation]:
    """`replace` の `data`・`content` のどちらか 1 つだけを持つかを確認する。"""
    if operation.data is None and operation.content is None:
        return [
            Violation(
                path=f"{prefix}.data",
                rule="replace には data か content が要ります",
                fix="全項目（data）か YAML の本文の文字列（content）のどちらか 1 つを指定してください",
            )
        ]
    if operation.data is not None and operation.content is not None:
        return [
            Violation(
                path=f"{prefix}.content",
                rule="replace には data と content を同時に指定できません",
                fix="data か content のどちらか 1 つにしてください",
            )
        ]
    return []


@dataclass(frozen=True)
class GivenKeys:
    """操作が持つ項目の操作のキーを、`op` によらずに並べた値（持たないキーは空）。"""

    data: YamlMapping
    set: YamlMapping
    unset: list[str]
    add_to: Mapping[str, list[YamlValue]]
    remove_from: Mapping[str, list[YamlValue]]
    text_edits: list[TextEdit]


def given_keys(operation: Operation) -> GivenKeys:
    """操作が持つ項目の操作のキーを並べる。"""
    match operation:
        case CreateOp() | ReplaceOp():
            return GivenKeys(
                data=operation.data or {},
                set={},
                unset=[],
                add_to={},
                remove_from={},
                text_edits=[],
            )
        case UpdateOp():
            return GivenKeys(
                data={},
                set=operation.set,
                unset=operation.unset,
                add_to=operation.add_to,
                remove_from=operation.remove_from,
                text_edits=operation.text_edits,
            )
        case RenameOp() | ReplaceTextOp():
            return GivenKeys(data={}, set={}, unset=[], add_to={}, remove_from={}, text_edits=[])
        case _:
            assert_never(operation)
