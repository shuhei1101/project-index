"""ツールの結果とエラーの変換。"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, cast

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML

from project_index.features.changes.types import ChangesResult, ContainsChange
from project_index.features.describe.types import KindSummary
from project_index.features.related.types import RelatedItem
from project_index.features.search.types import SearchItem, SnippetLine
from project_index.features.write.types import DeleteResult
from project_index.shared.json_types import YamlObject
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from _typeshed import DataclassInstance
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    from project_index.server.deps import Handlers
    from project_index.shared.errors import ProjectIndexError


class ToolRow(Protocol):
    """文書の MCP・管理の MCP のツールの表の行が満たす型（要求と結果の型の異なる行を 1 つの表に並べる）。"""

    @property
    def name(self) -> str:
        """ツール名。"""
        ...

    @property
    def annotations(self) -> ToolAnnotations:
        """ツールの注釈。"""
        ...

    def register(self, mcp: MCPServer, handlers: Handlers) -> None:
        """行のツールを MCP に登録する。"""
        ...


# 文書の MCP のサーバー名（プラグインの `.mcp.json` のキー）
DOCS_MCP_SERVER = "project-index"
# 管理の MCP のサーバー名（プラグインの `.mcp.json` のキー）
ADMIN_MCP_SERVER = "project-index-admin"
# 文書の MCP の instructions を描画するプロンプトの ID
DOCS_INSTRUCTIONS_PROMPT_ID = f"mcp/{DOCS_MCP_SERVER}/instructions"


def tool_prompt_id(server: str, tool: str) -> str:
    """ツールの description を描画するプロンプトの ID を作る（プロンプトの ID はハイフンだけを許す）。"""
    return f"mcp/{server}/tools/{tool.replace('_', '-')}"


DESCRIBE_HINT = "describe で使用方法（使用できる配信元・種類・スキーマ）を確認してください"


def _fields(value: DataclassInstance) -> YamlObject:
    """dataclass のフィールドを、JSON に出さない内部のフィールドを除いて辞書にする。"""
    return {
        item.name: getattr(value, item.name)
        for item in dataclasses.fields(value)
        if not item.metadata.get("internal")
    }


def _changes(value: ChangesResult) -> object:
    """区間の端を `range` の下にまとめる。"""
    data = _fields(value)
    data["range"] = {"from": data.pop("range_from"), "to": data.pop("range_to")}
    return _plain(data)


def _related(value: RelatedItem) -> object:
    """たどった関連を `via` の下にまとめる。"""
    data = _fields(value)
    data["via"] = {
        "from": data.pop("via_from"),
        "type": data.pop("via_type"),
        "direction": data.pop("via_direction"),
    }
    return _plain(data)


def _deleted(value: DeleteResult) -> object:
    """参照を外した文書を `id`・`version` の辞書の並びにする。"""
    data = _fields(value)
    data["unlinked"] = [{"id": doc_id, "version": version} for doc_id, version in value.unlinked]
    return _plain(data)


def _contains(value: ContainsChange) -> object:
    """区間の始点のキーを `from` にする。"""
    data = _fields(value)
    data["from"] = data.pop("from_")
    return _plain(data)


def _search_item(value: SearchItem) -> object:
    """検索の結果の 1 件。返す行が無くても、切り出したことが分かるよう `ranges: []` を出す。"""
    data = _plain(_fields(value))
    if value.ranges is not None and is_dict(data):
        data["ranges"] = [_plain(item) for item in value.ranges]
    return data


def _snippet_line(value: SnippetLine) -> object:
    """空の行も `line`・`text`・`hit` を全て出す。"""
    return {"line": value.line, "text": value.text, "hit": value.hit}


def _kind_summary(value: KindSummary) -> object:
    """種類の一覧の 1 行。SQLite の表の行の種類でなければ `sqlite` のキーを持たない。"""
    data = _plain(_fields(value))
    if not value.sqlite and is_dict(data):
        data.pop("sqlite", None)
    return data


def _shaped(value: object) -> tuple[bool, object]:
    """形を変えて出す結果の型なら、変換した値を返す（`(変換したか, 値)`）。"""
    match value:
        case ChangesResult():
            return True, _changes(value)
        case RelatedItem():
            return True, _related(value)
        case DeleteResult():
            return True, _deleted(value)
        case ContainsChange():
            return True, _contains(value)
        case SearchItem():
            return True, _search_item(value)
        case SnippetLine():
            return True, _snippet_line(value)
        case KindSummary():
            return True, _kind_summary(value)
        case _:
            return False, None


def _plain(value: object) -> object:
    """結果を JSON にできる辞書・配列・文字列にする（`None` と空の値は落とす）。"""
    shaped, converted = _shaped(value)
    if shaped:
        return converted
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _plain(_fields(value))
    # pydantic のモデル（SQLite の列の説明など）: 辞書にしてから直す
    if isinstance(value, BaseModel):
        return _plain(value.model_dump())
    if is_dict(value):
        return _plain_dict(value)
    if is_list(value) or isinstance(value, tuple):
        # isinstance で絞った tuple は要素の型が Unknown になるため、object の並びとして読む
        items = cast("Iterable[object]", value)
        return [_plain(item) for item in items]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _plain_dict(value: dict[object, object]) -> dict[str, object]:
    """辞書の値を再帰で直し、`None` と空の値（`""`・`[]`・`{}`）のキーを落とす。"""
    cleaned = {str(key): _plain(item) for key, item in value.items() if item is not None}
    return {key: item for key, item in cleaned.items() if item not in ("", [], {})}


def to_tool_result[T](
    result: T,
    fmt: Literal["markdown", "json"],
    render: Callable[[T], str] | None,
) -> CallToolResult:
    """サービスの結果を `format` に合わせて MCP の `CallToolResult` にする。"""
    if fmt == "markdown" and render is not None:
        return CallToolResult(content=[TextContent(type="text", text=render(result))])
    data = _plain(result)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


def _yaml(value: object) -> str:
    """辞書を YAML の文字列にする。"""
    yaml = YAML(typ="safe", pure=True)
    yaml.default_flow_style = False
    yaml.allow_unicode = True
    stream = StringIO()
    yaml.dump(value, stream)
    return stream.getvalue().rstrip("\n")


def tool_error(error: ProjectIndexError | ValidationError) -> CallToolResult:
    """`ProjectIndexError` と要求のモデルの検証の誤りを `isError: true` の結果にする。"""
    if isinstance(error, ValidationError):
        lines = ["InvalidArgumentError: 引数が正しくありません"]
        lines.extend(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        )
        lines.append(f"- {DESCRIBE_HINT}")
    else:
        lines = [f"{error.name}: {error.message}"]
        details = _plain(error.details())
        if details:
            lines.append(_yaml(details))
        lines.extend(f"- {step}" for step in error.next_steps)
    return CallToolResult(content=[TextContent(type="text", text="\n".join(lines))], is_error=True)


def tool_unexpected_error(error: Exception) -> CallToolResult:
    """`ProjectIndexError` でない例外を、例外の型と内容を持つ `isError: true` の結果にする。"""
    text = f"UnexpectedError: {type(error).__name__}: {error}"
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)
