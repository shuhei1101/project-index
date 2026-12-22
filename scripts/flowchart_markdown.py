"""標準入力の判定フローチャートの YAML 1 件を、図と注記を持つ Markdown にして標準出力へ出力する。

Usage:
# 判定フローチャート 1 件を Markdown にする
uv run --frozen python scripts/flowchart_markdown.py < docs/flowchart/flowchart-document-edit.yaml
"""

from __future__ import annotations

import argparse
import io
import sys
import traceback
from typing import TYPE_CHECKING, cast

from project_index.shared.narrowing import is_dict
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# 見出しを付けずに出力する概要の項目の ID
OVERVIEW_ID = "overview"

# 終了コード
_EXIT_OK = 0
_EXIT_INPUT_ERROR = 2
_EXIT_UNEXPECTED = 3


class FlowchartDocumentError(Exception):
    """判定フローチャートの YAML が、Markdown にできる構造でないことを表す例外。"""


def _use_utf8() -> None:
    """標準入力と標準出力の文字コードを UTF-8 にする。"""
    for stream in (sys.stdin, sys.stdout):
        # テストが差し替えたストリームは、文字コードを持たない
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")


def _required_text(mapping: Mapping[object, object], key: str, label: str) -> str:
    """必須の文字列を取り出す。無いか空なら入力の誤りにする。"""
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        msg = f"判定フローチャートに {label} がありません"
        raise FlowchartDocumentError(msg)
    return value.rstrip("\n")


def render_flowchart(document: Mapping[object, object]) -> str:
    """判定フローチャートの文書を、タイトル・概要・項目の並びの Markdown にする。"""
    blocks = [f"# {_required_text(document, 'name', 'name')}"]
    items = cast("Sequence[Mapping[object, object]]", document.get("items") or [])
    if not items:
        msg = "判定フローチャートに items がありません"
        raise FlowchartDocumentError(msg)

    previous_group: object = None
    for number, item in enumerate(items, start=1):
        name = _required_text(item, "name", f"items の {number} 件目の name")
        body = _required_text(item, "body", f"items の {number} 件目の body")
        group = item.get("group")
        if item.get("id") == OVERVIEW_ID:
            # 概要: 見出しを付けずに本文のみを出力する
            blocks.append(body)
        elif group:
            # グループの中の項目: グループの見出しは、直前の項目と違う場合のみ出力する
            if group != previous_group:
                blocks.append(f"## {group}")
            blocks += [f"### {name}", body]
        else:
            # グループを持たない項目: 項目の名前を見出しにする
            blocks += [f"## {name}", body]
        previous_group = group
    return "\n\n".join(blocks) + "\n"


def main(argv: list[str] | None = None) -> int:
    """標準入力の判定フローチャートの YAML を Markdown にして標準出力へ出力し、終了コードを返却する。"""
    _use_utf8()
    argparse.ArgumentParser(
        description="標準入力の判定フローチャートの YAML 1 件を Markdown にして標準出力へ出力する"
    ).parse_args(argv)
    try:
        document = load_yaml(sys.stdin.read())
        # 最上位が辞書でない入力は、判定フローチャートではない
        if not is_dict(document):
            msg = "判定フローチャートの最上位が辞書ではありません"
            raise FlowchartDocumentError(msg)
        markdown = render_flowchart(document)
    except (YamlLoadError, FlowchartDocumentError) as error:
        print(error, file=sys.stderr)
        return _EXIT_INPUT_ERROR
    except Exception:  # noqa: BLE001 - スクリプトの入口が、想定していない例外を終了コードで区別する
        traceback.print_exc()
        return _EXIT_UNEXPECTED
    sys.stdout.write(markdown)
    return _EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
