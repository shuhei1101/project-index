"""プロンプトの変数の値の、出どころを記録する値への変換。"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, assert_never, cast

import jinja2

from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import load_yaml

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from project_index.features.prompt_doc.types import (
        PromptVar,
        VarType,
    )


# フロー形式で引用符が要る文字（フローの区切り・コメント・キーの区切り・前後の空白・改行）
FLOW_QUOTE_PATTERN = re.compile(r"[,\[\]{}#\n]|: |:$|^\s|\s$")


class TracedStr(str):
    """変数のパスを持つ `str`（`{{ }}` の出力だけを `finalize` が区切りで囲む）。"""

    path: str

    def __new__(cls, value: str, *, path: str) -> TracedStr:
        obj = super().__new__(cls, value)
        obj.path = path
        return obj


class TracedInt(int):
    """変数のパスを持つ `int`。"""

    path: str

    def __new__(cls, value: int, *, path: str) -> TracedInt:
        obj = super().__new__(cls, value)
        obj.path = path
        return obj


class TracedFloat(float):
    """変数のパスを持つ `float`。"""

    path: str

    def __new__(cls, value: float, *, path: str) -> TracedFloat:
        obj = super().__new__(cls, value)
        obj.path = path
        return obj


TRACED_TYPES = (TracedStr, TracedInt, TracedFloat)


def _flow_scalar(value: object) -> str:
    """スカラーをフロー形式の中で読み戻せる 1 語にする。"""
    if value is None or isinstance(value, bool | int | float):
        return json.dumps(value)
    text = str(value)
    # フローの区切りの文字を含まず、YAML として読み戻して同じ文字列になるものは引用符で囲まない
    if text and not FLOW_QUOTE_PATTERN.search(text) and load_yaml(text) == text:
        return text
    return json.dumps(text, ensure_ascii=False)


def flow_yaml(value: object) -> str:
    """値を YAML のフロー形式の 1 行にする。"""
    if is_dict(value):
        return "{" + ", ".join(f"{_flow_scalar(k)}: {flow_yaml(v)}" for k, v in value.items()) + "}"
    if is_list(value) or isinstance(value, tuple):
        # isinstance で絞った tuple は要素の型が Unknown になるため、object の並びとして読む
        items = cast("Iterable[object]", value)
        return "[" + ", ".join(flow_yaml(item) for item in items) + "]"
    return _flow_scalar(value)


def flatten_vars(
    vars_: Mapping[str, PromptVar], *, prefix: str = ""
) -> list[tuple[str, PromptVar]]:
    """`vars` を深さ優先で辿り、パスと定義の組にする。"""
    result: list[tuple[str, PromptVar]] = []
    for name, var in vars_.items():
        path = f"{prefix}{name}"
        result.append((path, var))
        # 配列の要素がオブジェクトなら、要素のキーを `{パス}[].` の下に並べる
        if var.type == "array" and var.items is not None and var.items.properties:
            result.extend(flatten_vars(var.items.properties, prefix=f"{path}[]."))
        # オブジェクトのキーは `{パス}.` の下に並べる
        if var.properties:
            result.extend(flatten_vars(var.properties, prefix=f"{path}."))
    return result


def _finalize(value: object) -> object:
    """パス付きの値だけを区切りで囲む。"""
    if isinstance(value, TRACED_TYPES):
        return f"\ue000{value.path}\ue001{value}\ue002"
    return value


def build_environment() -> jinja2.Environment:
    """部品を描画する Jinja2 の Environment を作る。"""
    return jinja2.Environment(
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        autoescape=False,  # noqa: S701
        finalize=_finalize,
    )


def _matches(value: object, type_: VarType) -> bool:
    """値が定義の型に合うかを返す（`bool` は `integer`・`number` に合わない）。"""
    match type_:
        case "string":
            return isinstance(value, str)
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
        case "boolean":
            return isinstance(value, bool)
        case "array":
            return isinstance(value, list)
        case "object":
            return isinstance(value, dict)
        case _:
            assert_never(type_)


def _trace(value: object, var: PromptVar, path: str, problems: list[str]) -> object:
    """値を定義と並べて辿り、型を確かめてパス付きの値にする。"""
    # 型が合わない: 理由を加え、その下は辿らない
    if var.type is not None and not _matches(value, var.type):
        problems.append(f"`{path}` は {var.type} ですが、`{flow_yaml(value)}` が入っています")
        return value
    # 配列: 要素の定義があれば `{パス}[]` で辿る
    if is_list(value):
        items = var.items
        if items is None:
            return value
        return [_trace(item, items, f"{path}[]", problems) for item in value]
    # オブジェクト: 定義のあるキーだけを `{パス}.{キー}` で辿る
    if is_dict(value):
        return {
            key: _trace(item, var.properties[key], f"{path}.{key}", problems)
            if isinstance(key, str) and key in var.properties
            else item
            for key, item in value.items()
        }
    return _traced_scalar(value, path)


def _traced_scalar(value: object, path: str) -> object:
    """文字列・整数・小数をパス付きの値にする（bool は継承できないため囲まない）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return TracedStr(value, path=path)
    if isinstance(value, int):
        return TracedInt(value, path=path)
    if isinstance(value, float):
        return TracedFloat(value, path=path)
    return value


def build_values(
    vars_: Mapping[str, PromptVar], values: Mapping[str, object]
) -> tuple[dict[str, object], list[str]]:
    """例の組の値を `example` で埋め、型を確かめてパス付きの値にする。"""
    # 組に無い変数を example で埋める（example: null も値として埋める）
    filled = dict(values)
    for name, var in vars_.items():
        if name not in filled and "example" in var.model_fields_set:
            filled[name] = var.example
    problems: list[str] = []
    result = {
        name: _trace(value, vars_[name], name, problems) if name in vars_ else value
        for name, value in filled.items()
    }
    return result, problems
