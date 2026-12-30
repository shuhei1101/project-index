"""操作の文字列の代わりに指定したファイルの読み込み。"""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, assert_never

from project_index.features.write.operations import (
    TEXT_FILE_KEY,
    CreateOp,
    RenameOp,
    ReplaceOp,
    ReplaceOpInput,
    ReplaceTextOp,
    TextEdit,
    TextFile,
    UpdateOp,
    UpdateOpInput,
    check_operations,
    invalid_argument,
)
from project_index.features.write.types import WriteRequest
from project_index.shared.errors import Violation

if TYPE_CHECKING:
    from collections.abc import Sequence

    from project_index.features.write.operations import Operation, OperationInput
    from project_index.features.write.types import WriteToolRequest
    from project_index.shared.json_types import YamlObject, YamlValue

# 1 回の呼び出しで指定したファイルの大きさの合計の上限（バイト）。MCP の要求の本文の上限 4 MiB より小さくする
TEXT_FILES_MAX_BYTES = 3 * 1024 * 1024

# 値のパスとファイルを指定したオブジェクト（指定できない場所では `None`）を受けて、置き換える文字列を返す
type _VisitFile = Callable[[str, YamlObject | None], str]


def load_text_files(
    request: WriteToolRequest, *, max_bytes: int = TEXT_FILES_MAX_BYTES
) -> WriteRequest:
    """作業場所の配下のファイルを読み込み、ファイルの指定を内容の文字列に置き換えた要求にする。"""
    check_operations(request.operations)
    # ファイルの指定を、値の並びの順に集める
    found: list[tuple[str, YamlObject | None]] = []

    def collect(path: str, value: YamlObject | None) -> str:
        found.append((path, value))
        return ""

    _map_operations(request.operations, collect)
    # 集めたのと同じ順に、内容の文字列へ置き換える
    texts = iter(_read_texts(found, request.cwd, max_bytes))
    operations = _map_operations(request.operations, lambda _path, _value: next(texts))
    return WriteRequest.model_validate({**dict(request), "operations": operations})


def _map_operations(operations: Sequence[OperationInput], visit: _VisitFile) -> list[Operation]:
    """全ての操作の中のファイルの指定を、`visit` が返す文字列に置き換える。"""
    return [
        _map_operation(operation, f"operations[{index}]", visit)
        for index, operation in enumerate(operations)
    ]


def _map_operation(operation: OperationInput, path: str, visit: _VisitFile) -> Operation:
    """操作 1 件の中のファイルの指定を、`visit` が返す文字列に置き換える。"""
    match operation:
        case CreateOp():
            data = _map_optional(operation.data, f"{path}.data", visit)
            return operation.model_copy(update={"data": data})
        case UpdateOpInput():
            return UpdateOp(
                op=operation.op,
                id=operation.id,
                expected_version=operation.expected_version,
                set=_map_object(operation.set, f"{path}.set", visit),
                unset=operation.unset,
                add_to=_map_lists(operation.add_to, f"{path}.add_to", visit),
                # 削除する要素の値には、ファイルを指定できない
                remove_from=_map_lists(
                    operation.remove_from,
                    f"{path}.remove_from",
                    lambda value_path, _value: visit(value_path, None),
                ),
                text_edits=[
                    TextEdit(
                        field=edit.field,
                        old=edit.old,
                        new=_map_text(edit.new, f"{path}.text_edits[{index}].new", visit),
                        replace_all=edit.replace_all,
                    )
                    for index, edit in enumerate(operation.text_edits)
                ],
            )
        case ReplaceOpInput():
            content = operation.content
            return ReplaceOp(
                op=operation.op,
                id=operation.id,
                expected_version=operation.expected_version,
                data=_map_optional(operation.data, f"{path}.data", visit),
                content=None if content is None else _map_text(content, f"{path}.content", visit),
            )
        case RenameOp() | ReplaceTextOp():
            # ファイルを受ける値を持たない
            return operation
        case _:
            assert_never(operation)


def _map_text(value: str | TextFile, path: str, visit: _VisitFile) -> str:
    """文字列かファイルの指定を、文字列にする。"""
    if isinstance(value, TextFile):
        return visit(path, {TEXT_FILE_KEY: value.path})
    return value


def _map_lists(
    values: dict[str, list[YamlValue]], path: str, visit: _VisitFile
) -> dict[str, list[YamlValue]]:
    """項目ごとの配列の要素の中のファイルの指定を置き換える。"""
    return {
        key: [_map_value(item, f"{path}.{key}[{index}]", visit) for index, item in enumerate(items)]
        for key, items in values.items()
    }


def _map_optional(value: YamlObject | None, path: str, visit: _VisitFile) -> YamlObject | None:
    """省ける項目の並びの中のファイルの指定を置き換える。"""
    return None if value is None else _map_object(value, path, visit)


def _map_object(value: YamlObject, path: str, visit: _VisitFile) -> YamlObject:
    """`data`・`set` の項目の中のファイルの指定を置き換える。"""
    # `data`・`set` そのものは文字列でないため、ファイルを指定できない
    if TEXT_FILE_KEY in value:
        visit(path, None)
        return {}
    return {key: _map_value(item, f"{path}.{key}", visit) for key, item in value.items()}


def _map_value(value: YamlValue, path: str, visit: _VisitFile) -> YamlValue:
    """値と、その配下のファイルの指定を置き換える。"""
    if isinstance(value, dict):
        if TEXT_FILE_KEY in value:
            return visit(path, value)
        return {key: _map_value(item, f"{path}.{key}", visit) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_value(item, f"{path}[{index}]", visit) for index, item in enumerate(value)]
    return value


def _read_texts(
    found: list[tuple[str, YamlObject | None]], cwd: str | None, max_bytes: int
) -> list[str]:
    """指定された全てのファイルを確認してから読み込み、1 件でも読み込めなければ全ての違反を送出する。"""
    if not found:
        return []
    root = Path(cwd).resolve() if cwd else None
    # 形式・場所・種類を確認する
    located = [_locate(path, value, root) for path, value in found]
    # 大きさの合計を、内容を読み込む前に確認する
    total = sum(item[1] for item in located if not isinstance(item, Violation))
    results = [
        _load_text(path, item, total, max_bytes)
        for (path, _value), item in zip(found, located, strict=True)
    ]
    violations = [item for item in results if isinstance(item, Violation)]
    if violations:
        raise invalid_argument(violations)
    return [item for item in results if isinstance(item, str)]


def _locate(path: str, value: YamlObject | None, root: Path | None) -> tuple[Path, int] | Violation:
    """指定の形式と、ファイルが作業場所の配下の通常のファイルであることを確認し、場所と大きさを返す。"""
    if value is None:
        return Violation(
            path=path,
            rule=f"{TEXT_FILE_KEY} を指定できない値です",
            fix=f"{TEXT_FILE_KEY} は、書き込む文字列の値の代わりに指定してください",
        )
    name = value[TEXT_FILE_KEY]
    if len(value) != 1 or not isinstance(name, str) or not name:
        return Violation(
            path=path,
            rule=f"{TEXT_FILE_KEY} の指定は、空でないパスの文字列だけを持つオブジェクトにしてください",
            fix=f'{{"{TEXT_FILE_KEY}": "ファイルのパス"}} の形式で指定してください',
        )
    if root is None:
        return Violation(
            path=path,
            rule="作業場所がありません",
            fix="ファイルの内容を文字列で指定してください",
        )
    missing = Violation(
        path=path,
        rule=f"ファイルがありません: {name!r}",
        fix=f"作業場所（{root}）からの相対パスか絶対パスで指定してください（~ は展開しません）",
    )
    try:
        # `..` とリンクを解決した後の場所で判定する
        file = (root / name).resolve()
        if not file.is_relative_to(root):
            return Violation(
                path=path,
                rule=f"作業場所の外部を指しています: {name!r}",
                fix=f"作業場所（{root}）の配下のファイルを指定してください",
            )
        if not file.exists():
            return missing
        # フォルダ・名前付きパイプ・デバイスは読み込まない
        if not file.is_file():
            return Violation(
                path=path,
                rule=f"通常のファイルではありません: {name!r}",
                fix="テキストのファイルを指定してください",
            )
        return file, file.stat().st_size
    except OSError, ValueError:
        # パスに使えない文字・長すぎるパス・確認の間に消えたファイル
        return missing


def _load_text(
    path: str, located: tuple[Path, int] | Violation, total: int, max_bytes: int
) -> str | Violation:
    """確認を終えたファイル 1 件を読み込む。確認の違反と、大きさの合計の超過は、読み込まずに違反を返す。"""
    if isinstance(located, Violation):
        return located
    if total > max_bytes:
        return _too_large(path, total, max_bytes)
    file, _size = located
    return _read_text(path, file)


def _read_text(path: str, file: Path) -> str | Violation:
    """ファイルの内容を、改行を変換せずに UTF-8 の文字列にする。"""
    try:
        return file.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return Violation(
            path=path,
            rule="ファイルが UTF-8 のテキストではありません",
            fix="UTF-8 で保存したファイルを指定してください",
        )
    except OSError as error:
        return Violation(
            path=path,
            rule=f"ファイルを読み込めません: {error.strerror or type(error).__name__}",
            fix="ファイルの権限を確認してください",
        )


def _too_large(path: str, total: int, max_bytes: int) -> Violation:
    """大きさの合計の上限を超えた違反を作る。"""
    return Violation(
        path=path,
        rule=f"ファイルの大きさの合計 {total} バイトが、上限の {max_bytes} バイトを超えています",
        fix="操作を分けて呼ぶか、ファイルを小さくしてください",
    )
