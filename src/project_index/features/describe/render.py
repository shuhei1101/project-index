"""説明の Markdown。"""

from __future__ import annotations

from project_index.features.describe.types import (
    ColumnGuide,
    DirectCommitGuide,
    KindSchemaResult,
    OutsideSource,
    SourceGuideResult,
    SourceListResult,
)
from project_index.features.search.render import OUTSIDE_SCOPE_LINE

OUTSIDE_NONE_LINE = "なし"
NO_SOURCE_LINE = (
    "使用できる配信元はありません。配信元にするときは /project-index:setup を実行します。"
)
WARNINGS_LINE = "注意:"
WHEN_LINE = "使う場面:"
DIRECT_COMMIT_HEADING = "直コミット:"


# SQLite の表の行の種類の説明の後ろに付ける文
SQLITE_KIND_NOTE = "（SQLite の表の行・読み取り専用）"
# SQLite の表の行の種類のスキーマの後ろに置く行
SQLITE_SCHEMA_NOTE = (
    "SQLite の表の行の種類です。write_docs・delete_docs と list_changes の対象外です。"
)


# JSON 列内のキーの表の前に置く行
JSON_FIELDS_LINE = "JSON 列内のキー（search_docs の項目に指定できます）"


def _cell(text: str) -> str:
    """表のセルの文字列にする。"""
    return text.replace("|", "\\|").replace("\n", "<br>")


def _when_cell(when: list[str]) -> str:
    """使う場面の行を `<br>` でつないだ表のセルにする。"""
    return "<br>".join(_cell(line) for line in when)


def _place(result: SourceListResult) -> str:
    """作業場所の行を作る。"""
    workplace = result.workplace
    if workplace.source_id is None:
        return f"作業場所: {workplace.cwd}（どの配信元の中でもありません）"
    kind = "ワークツリー" if workplace.worktree is not None else "クローン本体"
    return f"作業場所: {workplace.cwd}（{workplace.source_id} の{kind}）"


def _source_list(result: SourceListResult) -> list[str]:
    """使える配信元の一覧（と作業範囲の外の一覧・警告）の行を作る。"""
    lines = [_place(result), ""]
    if result.sources:
        lines.extend(
            [
                "| source | 権限 | description | when | 直コミット |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in result.sources:
            access = f"{item.access}（作業中）" if item.current else item.access
            lines.append(
                f"| {_cell(item.source_id)} | {access} | {_cell(item.description)}"
                f" | {_when_cell(item.when)} | {_cell(', '.join(item.direct_commit_kinds))} |"
            )
    else:
        lines.append(NO_SOURCE_LINE)
    # 作業範囲の外の一覧を求められたときだけ、表か「なし」を続ける
    if result.outside_sources is not None:
        lines.extend(["", OUTSIDE_SCOPE_LINE, *_outside_rows(result.outside_sources)])
    # 警告か案内があれば「注意」を出す
    if result.warnings or result.warnings_note:
        lines.extend(["", WARNINGS_LINE])
        lines.extend(f"- {warning}" for warning in result.warnings)
    # 案内は箇条書きと分けて最後の行に出す
    if result.warnings_note:
        lines.extend(["", result.warnings_note])
    return lines


def _outside_rows(outside: list[OutsideSource]) -> list[str]:
    """作業範囲の外の配信元の表（無ければ「なし」の行）。"""
    if not outside:
        return [OUTSIDE_NONE_LINE]
    return [
        "| source | description | when |",
        "| --- | --- | --- |",
        *(
            f"| {_cell(item.id)} | {_cell(item.description)} | {_when_cell(item.when)} |"
            for item in outside
        ),
    ]


def _source_guide(result: SourceGuideResult, head: list[str]) -> list[str]:
    """配信元の説明書と種類の一覧・ブランチとタグ・ワークツリーの行を作る。"""
    lines = list(head)
    if result.when:
        lines.extend([WHEN_LINE, *(f"- {line}" for line in result.when), ""])
    lines.extend([result.instructions, "", "| kind | description |", "| --- | --- |"])
    lines.extend(
        f"| {_cell(kind.id)} | {_cell(kind.description + (SQLITE_KIND_NOTE if kind.sqlite else ''))} |"
        for kind in result.kinds
    )
    # 直コミットできる種類があれば、種類の表の後にブランチと種類を並べる
    if result.direct_commit is not None:
        lines.extend(_direct_commit_lines(result.direct_commit))
    if result.refs is not None:
        lines.extend(
            [
                "",
                f"ブランチ: {', '.join(result.refs.get('branches', []))}",
                f"タグ: {', '.join(result.refs.get('tags', []))}",
            ]
        )
    lines.extend(_tail_lines(result))
    return lines


def _direct_commit_lines(guide: DirectCommitGuide) -> list[str]:
    """直コミットのブランチと種類の行を作る。"""
    lines = ["", DIRECT_COMMIT_HEADING, f"- ブランチ: {guide.branch}"]
    if guide.branches:
        lines.append(f"- 上書きできるブランチ: {', '.join(guide.branches)}")
    names = [
        f"{kind}（メタデータだけ）" if kind in guide.metadata_only_kinds else kind
        for kind in guide.kinds
    ]
    lines.append(f"- 種類: {', '.join(names)}")
    return lines


def _tail_lines(result: SourceGuideResult) -> list[str]:
    """ワークツリーの表と警告の行を作る。"""
    lines: list[str] = []
    if result.worktrees:
        lines.extend(["", "| ワークツリー | ブランチ |", "| --- | --- |"])
        lines.extend(
            f"| {_cell(item.path)} | {_cell(item.branch or '')} |" for item in result.worktrees
        )
    if result.warnings:
        lines.extend(["", WARNINGS_LINE])
        lines.extend(f"- {warning}" for warning in result.warnings)
    return lines


def _json_field_lines(columns: list[ColumnGuide]) -> list[str]:
    """全ての列の JSON 列内のキーをまとめた表の行を作る（キーが無ければ空）。"""
    fields = [
        field for column in columns if column.json is not None for field in column.json.fields
    ]
    if not fields:
        return []
    return [
        "",
        JSON_FIELDS_LINE,
        "",
        "| 項目 | 型 |",
        "| --- | --- |",
        *(f"| {_cell(field.name)} | {field.type} |" for field in fields),
    ]


def _kind_schema(result: KindSchemaResult, head: list[str]) -> list[str]:
    """共通のキーと列名の対応と、種類のスキーマの行を作る。"""
    lines = list(head)
    if result.metadata:
        lines.extend(["| 共通のキー | 列名 |", "| --- | --- |"])
        lines.extend(
            f"| {_cell(key)} | {_cell(column)} |" for key, column in result.metadata.items()
        )
        lines.append("")
    # SQLite の表の行の種類: スキーマの YAML の代わりに列の表と対象外である旨を置く
    if result.columns is not None:
        lines.extend(["| 列 | 型 | 説明 |", "| --- | --- | --- |"])
        lines.extend(
            f"| {_cell(column.name)} | {column.type} | {_cell(column.description)} |"
            for column in result.columns
        )
        lines.extend([*_json_field_lines(result.columns), "", SQLITE_SCHEMA_NOTE])
        return lines
    lines.append(f"```yaml\n{result.schema_text.rstrip(chr(10))}\n```")
    return lines


def render_describe_markdown(
    result: SourceListResult | SourceGuideResult | KindSchemaResult,
) -> str:
    """`format: markdown` の本文を作る。"""
    if isinstance(result, SourceListResult):
        return "\n".join(_source_list(result)) + "\n"
    head = [OUTSIDE_SCOPE_LINE] if result.outside_scope else []
    if isinstance(result, SourceGuideResult):
        return "\n".join(_source_guide(result, head)) + "\n"
    return "\n".join(_kind_schema(result, head)) + "\n"
