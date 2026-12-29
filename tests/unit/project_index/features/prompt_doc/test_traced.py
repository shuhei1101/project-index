from __future__ import annotations

from typing import cast

import jinja2
import pytest

from project_index.features.prompt_doc.traced import (
    TracedStr,
    build_environment,
    build_values,
    flatten_vars,
)
from project_index.features.prompt_doc.types import PromptVar

MARK_START = ""


MARK_SEP = ""


MARK_END = ""


def test_flatten_vars() -> None:
    """配列とオブジェクトを辿る（正常系）。"""
    # 準備
    vars_ = {
        "character": PromptVar.model_validate(
            {"type": "object", "properties": {"display_name": {"type": "string"}}}
        ),
        "traits": PromptVar.model_validate(
            {
                "type": "array",
                "items": {"type": "object", "properties": {"name": {"type": "string"}}},
            }
        ),
    }
    # 実行
    result = flatten_vars(vars_)
    # 検証
    assert [path for path, _ in result] == [
        "character",
        "character.display_name",
        "traits",
        "traits[].name",
    ]


def test_build_environment() -> None:
    """未定義の変数を誤りにし、ブロックの改行を削る（正常系）。"""
    # 準備
    env = build_environment()
    loop = env.from_string("{% for x in xs %}\n- {{ x }}\n{% endfor %}\n")
    undefined = env.from_string("{{ y }}")
    # 実行
    result = loop.render(xs=["a"])
    # 検証
    assert result == "- a\n"
    with pytest.raises(jinja2.UndefinedError):
        undefined.render()


def test_build_environment_when_traced() -> None:
    """パス付きの値だけを区切りで囲む（正常系）。"""
    # 準備
    template = build_environment().from_string("{{ a }}/{{ b }}")
    # 実行
    result = template.render(a=TracedStr("x", path="a"), b="y")
    # 検証
    assert result == f"{MARK_START}a{MARK_SEP}x{MARK_END}/y"


def test_build_values() -> None:
    """省いた変数を example で埋め、パスを持たせる（正常系）。"""
    # 準備
    vars_ = {
        "character": PromptVar.model_validate(
            {
                "type": "object",
                "example": {"display_name": "ひな"},
                "properties": {"display_name": {"type": "string", "example": "ひな"}},
            }
        ),
        "traits": PromptVar.model_validate(
            {
                "type": "array",
                "example": [{"name": "好奇心"}],
                "items": {"type": "object", "properties": {"name": {"type": "string"}}},
            }
        ),
    }
    # 実行
    values, problems = build_values(vars_, {"traits": [{"name": "勤勉さ"}]})
    # 検証
    character = cast("dict[str, TracedStr]", values["character"])
    traits = cast("list[dict[str, TracedStr]]", values["traits"])
    assert character["display_name"] == "ひな"
    assert character["display_name"].path == "character.display_name"
    assert traits[0]["name"] == "勤勉さ"
    assert traits[0]["name"].path == "traits[].name"
    assert problems == []


def test_build_values_when_type_mismatch() -> None:
    """型の合わない値（異常系）。"""
    # 準備
    vars_ = {"traits": PromptVar.model_validate({"type": "array", "items": {"type": "string"}})}
    # 実行
    _, problems = build_values(vars_, {"traits": "oops"})
    # 検証
    assert problems == ["`traits` は array ですが、`oops` が入っています"]
