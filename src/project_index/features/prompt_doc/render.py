"""プロンプトの部品を Jinja2 で描画する（変数の値にパスを持たせ、描画結果の値を区切りで囲む）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import jinja2
from jinja2.environment import TemplateExpression

from project_index.features.prompt_doc.traced import build_values, flow_yaml
from project_index.features.prompt_doc.types import (
    PartSyntaxError,
    PromptDoc,
    PromptPart,
    RenderedExample,
    RenderedMessage,
    Role,
)
from project_index.shared.narrowing import is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# `kind: llm` で role の無い部品の役割
DEFAULT_ROLE: Role = "user"
# `kind: hook` で描画した結果がこの字数を超えた組に注意を出す
HOOK_TEXT_WARN_CHARS = 1000
# 描画結果の変数の値を囲む区切り（私用領域の文字 U+E000 パス U+E001 値 U+E002）
VALUE_MARK_PATTERN = re.compile("\ue000(?P<path>[^\ue001]*)\ue001(?P<value>[^\ue002]*)\ue002")
# llm の同じ役割の部品の本文をつなぐ区切り
LLM_PART_SEPARATOR = "\n\n"


@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledPart:
    """部品 1 件の `when` と言語ごとの本文のテンプレート。"""

    part: PromptPart
    when: TemplateExpression | None
    texts: dict[str, jinja2.Template]


def _strip_braces(expr: str) -> str:
    """前後の空白を除き、`{{ }}` で囲んだ式はそれを外す。"""
    stripped = expr.strip()
    if stripped.startswith("{{") and stripped.endswith("}}"):
        return stripped[2:-2]
    return stripped


def compile_parts(
    doc: PromptDoc, *, env: jinja2.Environment
) -> tuple[dict[str, CompiledPart], list[PartSyntaxError]]:
    """部品の本文と `when` をテンプレートにし、構文の誤りを集める。"""
    compiled: dict[str, CompiledPart] = {}
    errors: list[PartSyntaxError] = []
    for part in doc.parts:
        part_errors: list[PartSyntaxError] = []
        when: TemplateExpression | None = None
        if part.when is not None:
            try:
                when = env.compile_expression(_strip_braces(part.when))
            except jinja2.TemplateSyntaxError as error:
                part_errors.append(
                    PartSyntaxError(
                        part_id=part.id,
                        field="when",
                        line=error.lineno,
                        message=error.message or "",
                    )
                )
        texts: dict[str, jinja2.Template] = {}
        for text in part.texts:
            try:
                texts[text.lang] = env.from_string(text.text)
            except jinja2.TemplateSyntaxError as error:
                part_errors.append(
                    PartSyntaxError(
                        part_id=part.id,
                        field=f"texts[{text.lang}]",
                        line=error.lineno,
                        message=error.message or "",
                    )
                )
        # 誤りのある部品は結果から外す
        if part_errors:
            errors.extend(part_errors)
        else:
            compiled[part.id] = CompiledPart(part=part, when=when, texts=texts)
    return compiled, errors


def _syntax_problem(error: PartSyntaxError) -> str:
    """構文の誤りを描画できない理由の 1 行にする。"""
    line = f"（{error.line} 行目）" if error.line is not None else ""
    return f"部品 `{error.part_id}` の {error.field}{line}: {error.message}"


def _failed(problems: list[str]) -> RenderedExample:
    """描画できなかった組の結果を作る。"""
    return RenderedExample(messages=[], unused=[], char_count=0, problems=problems)


def _messages(doc: PromptDoc, rendered: list[tuple[Role | None, str]]) -> list[RenderedMessage]:
    """描画した本文をメッセージにまとめる。"""
    # llm 以外: 全てをつないで 1 件にする
    if doc.kind != "llm":
        return [_message(None, "".join(text for _, text in rendered))]
    # llm: 並び順のまま、連続する同じ役割の本文をつなぐ（役割の無い部品は DEFAULT_ROLE）
    runs: list[tuple[Role, list[str]]] = []
    for part_role, text in rendered:
        role = part_role or DEFAULT_ROLE
        # 直前と同じ役割: 直前のメッセージにつなぐ
        if runs and runs[-1][0] == role:
            runs[-1][1].append(text)
        else:
            runs.append((role, [text]))
    return [_message(role, LLM_PART_SEPARATOR.join(texts)) for role, texts in runs]


def _message(role: Role | None, marked: str) -> RenderedMessage:
    """区切り付きの本文から、区切りを外した本文を持つメッセージを作る。"""
    return RenderedMessage(
        role=role, text=VALUE_MARK_PATTERN.sub(lambda m: m["value"], marked), marked=marked
    )


class _RenderError(Exception):
    """例の組を描画できない理由 1 件を持つ例外。"""

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


@dataclass(slots=True)
class _Rendering:
    """例の組の描画の途中の状態。"""

    # 描画した (役割, 本文) の並び
    rendered: list[tuple[Role | None, str]] = field(default_factory=list[tuple[Role | None, str]])
    # メッセージに入った部品の id
    drawn: set[str] = field(default_factory=set[str])
    # その言語の本文が無かった部品の id
    missing_lang: set[str] = field(default_factory=set[str])


def group_parts(parts: Sequence[PromptPart]) -> list[list[PromptPart]]:
    """部品を並び順にまとめ、連続する同じ `x-each` の `var` の部品を 1 つのまとまりにする。"""
    groups: list[list[PromptPart]] = []
    for part in parts:
        previous = groups[-1][0].each if groups else None
        # 直前のまとまりと同じ配列を繰り返す部品: 直前のまとまりに加える
        if part.each is not None and previous is not None and previous.var == part.each.var:
            groups[-1].append(part)
        else:
            groups.append([part])
    return groups


def _group_values(group: list[PromptPart], values: Mapping[str, object]) -> list[dict[str, object]]:
    """まとまりを描画する回ごとの値を返す（x-each は要素ごとに `as` の名前で要素を加える）。"""
    each = group[0].each
    # x-each の無いまとまり: 組の値で 1 回描画する
    if each is None:
        return [dict(values)]
    items = values.get(each.var)
    # 値が無い: 描画しない
    if items is None:
        return []
    # 配列でない: 組を描画できない
    if not is_list(items):
        problem = f"`x-each` の `{each.var}` は配列ではありません: `{flow_yaml(items)}`"
        raise _RenderError(problem)
    return [{**values, each.as_: item} for item in items]


def _render_part(
    compiled_part: CompiledPart, values: Mapping[str, object], lang: str, state: _Rendering
) -> None:
    """部品 1 つを描画し、本文が空でなければ状態に追加する。"""
    part = compiled_part.part
    try:
        # when が偽: 描画しない
        if compiled_part.when is not None and not compiled_part.when(**values):
            return
        template = compiled_part.texts.get(lang)
        # その言語の本文が無い: 描画せず記録する
        if template is None:
            state.missing_lang.add(part.id)
            return
        text = template.render(**values)
    except jinja2.UndefinedError as error:
        problem = f"未定義の変数: {error.message}"
        raise _RenderError(problem) from error
    # 描画中のどの例外も、組の注意書きにして他の組の描画を続ける（利用者のテンプレートはサンドボックスで動かさず、送る例外を絞れない）
    except Exception as error:
        problem = f"部品 `{part.id}` を描画できません: {type(error).__name__}: {error}"
        raise _RenderError(problem) from error
    # 本文が空: メッセージに追加しない
    if not text:
        return
    state.rendered.append((part.role, text))
    state.drawn.add(part.id)


def render_example(
    doc: PromptDoc,
    *,
    compiled: Mapping[str, CompiledPart],
    syntax_errors: Sequence[PartSyntaxError],
    values: Mapping[str, object],
    lang: str,
) -> RenderedExample:
    """例の組を 1 言語で描画し、メッセージ・使わなかった部品・字数を返す。"""
    # 構文の誤った部品があると注入文を作れない
    if syntax_errors:
        return _failed([_syntax_problem(error) for error in syntax_errors])
    traced, problems = build_values(doc.vars, values)
    if problems:
        return _failed(problems)
    # まとまりを並び順に、x-each は要素ごとに描画する
    state = _Rendering()
    try:
        for group in group_parts(doc.parts):
            for group_values in _group_values(group, traced):
                for part in group:
                    _render_part(compiled[part.id], group_values, lang, state)
    except _RenderError as error:
        return _failed([error.problem])
    # メッセージに入らなかった部品を、並び順に 1 回ずつ並べる
    unused = [
        f"{part.id}（{lang} の本文なし）" if part.id in state.missing_lang else part.id
        for part in doc.parts
        if part.id not in state.drawn
    ]
    messages = _messages(doc, state.rendered)
    return RenderedExample(
        messages=messages,
        unused=unused,
        char_count=sum(len(message.text) for message in messages),
        problems=[],
    )
