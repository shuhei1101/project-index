"""パッケージに入れた移し替えの手順を読み、メモリの上の YAML に当てる。"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from typing import TYPE_CHECKING, Literal, assert_never, cast

from ruamel.yaml.comments import CommentedMap

from project_index.features.migrate.types import (
    MIGRATIONS_DIR,
    STEPS_FILE,
    MigrationFailedError,
    MigrationStep,
)
from project_index.shared.narrowing import as_optional_str, is_dict, is_list
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from importlib.resources.abc import Traversable

    from project_index.shared.json_types import YamlObject, YamlValue

OPERATIONS = ("rename", "add", "delete", "lift", "unwrap", "move")
ARRAY_SUFFIX = "[]"
WILDCARD = "*"


def load_steps(
    kind: Literal["settings", "project-index"], *, mine: str, current: str
) -> list[MigrationStep]:
    """対象のバージョンより新しく参照できるバージョン以下の手順を、古い順に読む。"""
    root = resources.files("project_index") / MIGRATIONS_DIR / kind
    if not root.is_dir():
        return []
    versions = sorted(
        int(entry.name)
        for entry in root.iterdir()
        if entry.name.isdecimal() and int(mine) < int(entry.name) <= int(current)
    )
    steps: list[MigrationStep] = []
    for number in versions:
        name = str(number)
        steps.extend(_read_version(root / name / STEPS_FILE, name))
    return steps


def _read_version(file: Traversable, version: str) -> list[MigrationStep]:
    """1 つのバージョンの `steps.yaml` を手順にする。"""
    label = f"{version}/{STEPS_FILE}"
    try:
        value = load_yaml(file.read_text(encoding="utf-8"), file=label)
    except (OSError, YamlLoadError) as error:
        msg = f"{label}: {error}"
        raise MigrationFailedError(msg) from error
    rows = value.get("steps") if is_dict(value) else None
    if not is_list(rows):
        msg = f"{label}: steps の並びがありません"
        raise MigrationFailedError(msg)
    return [_step_of(row, label, version) for row in rows]


def _step_of(row: object, label: str, version: str) -> MigrationStep:
    """`steps.yaml` の 1 行を手順にする。"""
    # 操作は選択肢の中だけ。改名と引き上げは新しいキーを持ち、引き上げは取り出すキーも持つ
    op = row.get("op") if is_dict(row) else None
    if not is_dict(row) or op not in OPERATIONS:
        msg = f"{label}: op は {'・'.join(OPERATIONS)} のどれかです"
        raise MigrationFailedError(msg)
    if op in ("rename", "lift", "move") and not row.get("to"):
        msg = f"{label}: {op} には to が要ります（{row.get('path')}）"
        raise MigrationFailedError(msg)
    # 移動の移す先は `{オブジェクト}.{キー}` の 2 階層
    if op == "move" and str(row.get("to")).count(".") != 1:
        msg = f"{label}: move の to は {{オブジェクト}}.{{キー}} です（{row.get('path')}）"
        raise MigrationFailedError(msg)
    if op == "lift" and not row.get("take"):
        msg = f"{label}: lift には take が要ります（{row.get('path')}）"
        raise MigrationFailedError(msg)
    match = row.get("match")
    return MigrationStep(
        version=version,
        op=op,
        path=str(row.get("path", "")),
        description=str(row.get("description", "")),
        to=as_optional_str(row.get("to")),
        # 手順の YAML から読んだ値
        value=cast("YamlValue", row.get("value")),
        match=cast("YamlObject", match) if is_dict(match) else None,
        take=as_optional_str(row.get("take")),
    )


@dataclass(frozen=True)
class _Parent:
    """末尾のキーを持つ親の辞書と、その親の辞書を持つ辞書（`lift` が使う）。"""

    node: CommentedMap
    owner: CommentedMap | None = None
    owner_key: str | None = None


def _parents(data: CommentedMap, parts: list[str]) -> list[_Parent]:
    """キーのパスの末尾の手前までをたどり、末尾のキーを持つ親の辞書を集める。"""
    parents = [_Parent(data)]
    for part in parts:
        parents = [child for parent in parents for child in _children(parent, part)]
    return parents


def _children(parent: _Parent, part: str) -> list[_Parent]:
    """親の辞書の 1 つのキーの先の辞書を返す（`{キー}[]` は配列の要素の辞書ごと）。"""
    key = part.removesuffix(ARRAY_SUFFIX)
    child = parent.node.get(key)
    if part.endswith(ARRAY_SUFFIX):
        return (
            [_Parent(item) for item in child if isinstance(item, CommentedMap)]
            if is_list(child)
            else []
        )
    return [_Parent(child, parent.node, key)] if isinstance(child, CommentedMap) else []


def _rename(parent: CommentedMap, step: MigrationStep, key: str) -> None:
    """同じ位置・同じコメントでキーを改名する。"""
    to = cast("str", step.to)
    if to in parent:
        msg = f"{step.version}: {step.path} を {to} に改名できません（{to} があります）"
        raise MigrationFailedError(msg)
    position = list(parent).index(key)
    comment = parent.ca.items.pop(key, None)
    value = parent.pop(key)
    parent.insert(position, to, value)
    if comment is not None:
        parent.ca.items[to] = comment


def _matches(value: object, step: MigrationStep) -> bool:
    """値が辞書で、`match` のキーと値を全て持つか（`match` が無ければ辞書なら当たる）。"""
    if not is_dict(value):
        return False
    return all(key in value and value[key] == item for key, item in (step.match or {}).items())


def _lift(parent: _Parent, step: MigrationStep, key: str) -> None:
    """値の `take` を、親の辞書を持つ辞書の `to` に置き、キーを削除する。"""
    value = parent.node[key]
    take = cast("str", step.take)
    to = cast("str", step.to)
    if parent.owner is None or not _matches(value, step) or take not in value:
        return
    if to in parent.owner:
        msg = f"{step.version}: {step.path} を {to} に引き上げられません（{to} があります）"
        raise MigrationFailedError(msg)
    parent.owner[to] = value[take]
    del parent.node[key]
    # 親の辞書が空になったら、親の辞書も削除する
    if not parent.node and parent.owner_key is not None:
        del parent.owner[parent.owner_key]


def _unwrap(parent: CommentedMap, step: MigrationStep, key: str) -> None:
    """辞書の値を、`take` の値（無ければキー名）に置き換える。"""
    value = parent[key]
    if _matches(value, step):
        parent[key] = value.get(step.take, key) if step.take is not None else key


def _move(parent: CommentedMap, step: MigrationStep, key: str) -> None:
    """値とコメントを、同じ親の下の `to` のオブジェクト（無ければ作る）の末尾へ移す。"""
    group, name = cast("str", step.to).split(".")
    target = parent.get(group)
    # 移す先のキーがあるか、オブジェクトの位置に別の値がある
    if group in parent and (not isinstance(target, CommentedMap) or name in target):
        msg = f"{step.version}: {step.path} を {step.to} に移せません（{group} に値があります）"
        raise MigrationFailedError(msg)
    position = list(parent).index(key)
    comment = cast("object", parent.ca.items.pop(key, None))
    value = cast("object", parent.pop(key))
    if not isinstance(target, CommentedMap):
        target = CommentedMap()
        parent.insert(position, group, target)
    target[name] = value
    if comment is not None:
        target.ca.items[name] = comment


def _apply_key(parent: _Parent, step: MigrationStep, key: str) -> None:
    """親の辞書の 1 つのキーに操作を当てる。"""
    node = parent.node
    # add のほかは、キーが無ければ何もしない
    if key not in node:
        if step.op == "add":
            node[key] = step.value
        return
    match step.op:
        case "rename":
            _rename(node, step, key)
        case "add":
            pass
        case "delete":
            if step.value is None or node[key] == step.value:
                del node[key]
        case "lift":
            _lift(parent, step, key)
        case "unwrap":
            _unwrap(node, step, key)
        case "move":
            _move(node, step, key)
        case _:
            assert_never(step.op)


def apply_step(data: CommentedMap, step: MigrationStep) -> None:
    """メモリの上の YAML に 1 つの手順を当てる。"""
    *parents_path, key = step.path.split(".")
    for parent in _parents(data, parents_path):
        # 末尾が `*` なら親の辞書の全てのキーに当てる（キーが無い親では何もしない）
        keys = list(parent.node) if key == WILDCARD else [key]
        for name in keys:
            _apply_key(parent, step, name)
