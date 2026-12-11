"""列名が `[]`・`[{キー}]` を含む共通のキーへの操作を、オブジェクトの配列の要素へ当てる処理。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.documents.field_paths import ANY_DEPTH_PREFIX
from project_index.features.write.types import SkippedOperation
from project_index.shared.errors import Violation
from project_index.shared.narrowing import as_yaml_list, is_list

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from project_index.features.write.operations import GivenKeys
    from project_index.shared.json_types import YamlMapping, YamlValue

__all__ = [
    "ALL_KEY_PATTERN",
    "SELECTED_KEY_PATTERN",
    "any_depth_violations",
    "apply_all_key",
    "apply_selected_key",
    "array_keys",
    "missing_element",
    "name_violations",
]


def missing_element(value: object) -> str:
    """`remove_from` の値・名前に該当する要素が無いことの理由を返す。"""
    return f"{value} の要素がありません"


ALL_KEY_PATTERN = re.compile(r"^(?P<array>[^\[\]]+)\[\]\.(?P<item>[^.\[\]]+)$")
SELECTED_KEY_PATTERN = re.compile(
    r"^(?P<array>[^\[\]]+)\[(?P<flag>[^.\[\]]+)\]\.(?P<item>[^.\[\]]+)$"
)


def array_keys(
    metadata: Mapping[str, str],
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str, str]]]:
    """全ての要素のキー（キー → 配列・項目）と選んだ要素のキー（キー → 配列・真偽値のキー・項目）を集める。"""
    all_keys: dict[str, tuple[str, str]] = {}
    selected_keys: dict[str, tuple[str, str, str]] = {}
    for key, column in metadata.items():
        # `**.` の列名はどの深さの列もまとめるキーで、配列の要素へ書き戻さない
        if column.startswith(ANY_DEPTH_PREFIX):
            continue
        if matched := ALL_KEY_PATTERN.match(column):
            all_keys[key] = (matched["array"], matched["item"])
        elif matched := SELECTED_KEY_PATTERN.match(column):
            selected_keys[key] = (matched["array"], matched["flag"], matched["item"])
    return all_keys, selected_keys


def _rebuild(
    elements: list[dict[object, object]], item: str, names: Iterable[object]
) -> list[dict[object, object]]:
    """渡した名前の並びで配列を作り直す（元からあった名前の要素は他のキーを保つ）。"""
    by_name = {element.get(item): element for element in elements}
    return [by_name.get(name, {item: name}) for name in names]


def apply_all_key(
    elements: list[dict[object, object]],
    item: str,
    key: str,
    keys: GivenKeys,
    data: YamlMapping,
    skipped: list[SkippedOperation],
) -> tuple[list[dict[object, object]], bool]:
    """全ての要素のキーへの操作を当て、配列と列を削除したかを返す。"""
    if key in data:
        elements = _rebuild(elements, item, as_yaml_list(data[key]))
    if key in keys.set:
        elements = _rebuild(elements, item, as_yaml_list(keys.set[key]))
    # 同じ名前を削除してから追加する
    if key in keys.remove_from:
        elements = _remove_names(elements, item, key, keys.remove_from[key], skipped)
    if key in keys.add_to:
        present = {element.get(item) for element in elements}
        for name in keys.add_to[key]:
            if name not in present:
                elements.append({item: name})
                present.add(name)
    return elements, key in keys.unset


def _remove_names(
    elements: list[dict[object, object]],
    item: str,
    key: str,
    removed: list[YamlValue],
    skipped: list[SkippedOperation],
) -> list[dict[object, object]]:
    """項目が `removed` の名前の要素を除き、配列に無い名前を `skipped` に足す。"""
    present = {element.get(item) for element in elements}
    skipped.extend(_missing_names(removed, present, key))
    return [element for element in elements if element.get(item) not in removed]


def _missing_names(
    names: Iterable[object], present: set[object], key: str
) -> list[SkippedOperation]:
    """`remove_from` の名前のうち、配列に無い名前を何もしなかった操作にする。"""
    return [
        SkippedOperation(path=f"remove_from.{key}", reason=missing_element(name))
        for name in names
        if name not in present
    ]


def _mark(elements: list[dict[object, object]], flag: str, item: str, chosen: set[object]) -> None:
    """選んだ名前の要素だけに真偽値のキーを立て、他の要素からは削除する。"""
    for element in elements:
        if element.get(item) in chosen:
            element[flag] = True
        else:
            element.pop(flag, None)


def _known(
    names: Iterable[object], by_name: Mapping[object, object], where: str, problem: _Problem
) -> tuple[list[object], list[Violation]]:
    """配列にある名前と、配列に無い名前の違反を返す。"""
    found: list[object] = []
    violations: list[Violation] = []
    for name in names:
        if name in by_name:
            found.append(name)
        else:
            violations.append(
                Violation(
                    path=f"operations[{problem.index}].{where}.{problem.key}",
                    rule=f"{name} は {problem.label} にありません",
                )
            )
    return found, violations


@dataclass(frozen=True)
class _Problem:
    """選んだ要素のキーの違反に記載する、操作の位置・キー・配列の名前。"""

    index: int
    key: str
    label: str


def apply_selected_key(
    elements: list[dict[object, object]],
    names_of: tuple[str, str],
    key: str,
    keys: GivenKeys,
    data: YamlMapping,
    *,
    label: str,
    index: int,
    skipped: list[SkippedOperation],
) -> list[Violation]:
    """選んだ要素のキーへの操作を配列へ当て、配列に無い名前の違反を返す。"""
    flag, item = names_of
    by_name = {element.get(item): element for element in elements}
    problem = _Problem(index=index, key=key, label=label)
    violations: list[Violation] = []
    # data・set は渡した名前の要素だけを選び直す
    for where, values in (("data", data), ("set", keys.set)):
        if key in values:
            chosen, missing = _known(as_yaml_list(values[key]), by_name, where, problem)
            violations.extend(missing)
            _mark(elements, flag, item, set(chosen))
    # 同じ名前の真偽値のキーを削除してから立てる
    if key in keys.remove_from:
        skipped.extend(_missing_names(keys.remove_from[key], set(by_name), key))
        for name in keys.remove_from[key]:
            if name in by_name:
                by_name[name].pop(flag, None)
    if key in keys.add_to:
        chosen, missing = _known(keys.add_to[key], by_name, "add_to", problem)
        violations.extend(missing)
        for name in chosen:
            by_name[name][flag] = True
    if key in keys.unset:
        _mark(elements, flag, item, set())
    return violations


def name_violations(
    keys: GivenKeys, data: YamlMapping, collected: set[str], *, index: int
) -> list[Violation]:
    """集めたキーへの文字列の置き換えと、名前（文字列）の配列でない値を違反にする。"""
    violations = [
        Violation(
            path=f"operations[{index}].text_edits[{number}].field",
            rule=f"{edit.field} は文字列の項目ではありません",
        )
        for number, edit in enumerate(keys.text_edits)
        if edit.field in collected
    ]
    for field, values in (
        ("data", data),
        ("set", keys.set),
        ("add_to", keys.add_to),
        ("remove_from", keys.remove_from),
    ):
        violations.extend(
            Violation(
                path=f"operations[{index}].{field}.{key}",
                rule=f"{key} は名前（文字列）の配列で指定します",
            )
            for key, value in values.items()
            if key in collected and not _is_names(value)
        )
    return violations


def _is_names(value: object) -> bool:
    """値が名前（文字列）の配列か。"""
    return is_list(value) and all(isinstance(name, str) for name in value)


def _head_key(path: str) -> str:
    """項目のパスの先頭のキー。"""
    return re.split(r"[.\[]", path, maxsplit=1)[0]


def any_depth_violations(
    keys: GivenKeys, metadata: Mapping[str, str], *, index: int
) -> list[Violation]:
    """列名が `**.` で始まる共通のキーへの操作を違反にする。"""
    columns = {
        key: column for key, column in metadata.items() if column.startswith(ANY_DEPTH_PREFIX)
    }
    if not columns:
        return []
    targets: list[tuple[str, str]] = [
        (f"operations[{index}].{field}.{path}", path)
        for field, values in (
            ("data", keys.data),
            ("set", keys.set),
            ("add_to", keys.add_to),
            ("remove_from", keys.remove_from),
        )
        for path in values
    ]
    targets += [(f"operations[{index}].unset", path) for path in keys.unset]
    targets += [
        (f"operations[{index}].text_edits[{number}].field", edit.field)
        for number, edit in enumerate(keys.text_edits)
    ]
    return [
        Violation(
            path=where,
            rule=(f"{key} は文書の中の複数の列（{columns[key]}）をまとめたキーで、書き込めません"),
            fix="列名の項目のパス（`refs`・`functions[0].refs` など）で指定してください",
        )
        for where, path in targets
        if (key := _head_key(path)) in columns
    ]
