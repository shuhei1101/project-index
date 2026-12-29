"""scripts/flowchart_markdown.py の単体テスト。"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

# --- 判定フローチャートの変換 ---


def test_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """標準入力の判定フローチャートを Markdown にする（正常系）。"""
    from flowchart_markdown import main

    # 準備
    text = """\
id: flowchart-sample
name: 見本の選び方
items:
  - id: overview
    name: 概要
    body: 見本を選ぶ。
  - id: flow-01
    group: 判定
    name: 判定フロー
    body: 図
"""
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    # 実行
    result = main([])
    # 検証
    assert result == 0
    assert (
        capsys.readouterr().out
        == """\
# 見本の選び方

見本を選ぶ。

## 判定

### 判定フロー

図
"""
    )


def test_main_when_invalid_yaml(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """YAML として読み込めない入力を誤りにする（異常系）。"""
    from flowchart_markdown import main

    # 準備
    monkeypatch.setattr("sys.stdin", io.StringIO("name: [閉じていない\n"))
    # 実行
    result = main([])
    # 検証
    assert result == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() != ""


def test_main_when_not_mapping(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """最上位が配列の入力を誤りにする（異常系）。"""
    from flowchart_markdown import main

    # 準備
    monkeypatch.setattr("sys.stdin", io.StringIO("- name: 見本の選び方\n"))
    # 実行
    result = main([])
    # 検証
    assert result == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "最上位" in captured.err


def test_main_when_unexpected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """想定していない例外を終了コードで区別する（異常系）。"""
    from flowchart_markdown import main

    # 準備
    def _raise(document: Mapping[object, object]) -> str:
        """想定していない例外を送出する。"""
        msg = f"想定していない例外: {document['name']}"
        raise RuntimeError(msg)

    monkeypatch.setattr("sys.stdin", io.StringIO("name: 見本の選び方\n"))
    monkeypatch.setattr("flowchart_markdown.render_flowchart", _raise)
    # 実行
    result = main([])
    # 検証
    assert result == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" in captured.err
    assert "想定していない例外: 見本の選び方" in captured.err


# --- 判定フローチャートの描画 ---


def test_render_flowchart() -> None:
    """概要・グループを持つ項目・グループを持たない項目を並べる（正常系）。"""
    from flowchart_markdown import render_flowchart

    # 準備
    document: Mapping[object, object] = {
        "name": "見本の選び方",
        "items": [
            {"id": "overview", "name": "概要", "body": "見本を選ぶ。\n"},
            {
                "id": "flow-01",
                "group": "判定",
                "name": "判定フロー",
                "body": '<!-- map: {"title": "見本の選び方"} -->\n\n図\n\n<!-- /map -->',
            },
            {"id": "note-01", "name": "判定の後", "body": "見本を入れる。"},
        ],
    }
    # 実行
    result = render_flowchart(document)
    # 検証
    assert (
        result
        == """\
# 見本の選び方

見本を選ぶ。

## 判定

### 判定フロー

<!-- map: {"title": "見本の選び方"} -->

図

<!-- /map -->

## 判定の後

見本を入れる。
"""
    )


def test_render_flowchart_when_same_group() -> None:
    """同じグループの見出しを繰り返さない（正常系）。"""
    from flowchart_markdown import render_flowchart

    # 準備
    document: Mapping[object, object] = {
        "name": "見本の選び方",
        "items": [
            {"id": "a-01", "group": "判定", "name": "項目 1", "body": "本文 1"},
            {"id": "a-02", "group": "判定", "name": "項目 2", "body": "本文 2"},
            {"id": "b-01", "group": "補足", "name": "項目 3", "body": "本文 3"},
        ],
    }
    # 実行
    result = render_flowchart(document)
    # 検証
    assert (
        result
        == """\
# 見本の選び方

## 判定

### 項目 1

本文 1

### 項目 2

本文 2

## 補足

### 項目 3

本文 3
"""
    )


def test_render_flowchart_when_map() -> None:
    """図と注記の本文を変えない（正常系）。"""
    from flowchart_markdown import render_flowchart

    # 準備
    body = (
        '<!-- map: {"title": "見本の選び方"} -->\n\n'
        '```mermaid\nflowchart TB\n  q1{"入れるか|開くか"}\n```\n\n'
        '<!-- map-data: {"version": 1, "notes": {"q1": {"annotations": ["sample-n1"]}}} -->\n\n'
        "<!-- /map -->\n\n"
        "※[sample-n1]: 入れるか: 初めて使用する場合。\n"
        "    2 回目以降は開く。"
    )
    document: Mapping[object, object] = {
        "name": "見本の選び方",
        "items": [{"id": "flow-01", "group": "判定", "name": "判定フロー", "body": body}],
    }
    # 実行
    result = render_flowchart(document)
    # 検証
    assert body in result


def test_render_flowchart_when_metadata() -> None:
    """メタデータを出力しない（正常系）。"""
    from flowchart_markdown import render_flowchart

    # 準備
    document: Mapping[object, object] = {
        "id": "flowchart-sample",
        "description": "見本を選ぶ際に参照する。",
        "aliases": ["見本の決め方"],
        "tags": [{"name": "topic:見本", "main": True}],
        "name": "見本の選び方",
        "items": [{"id": "overview", "name": "概要", "body": "見本を選ぶ。"}],
    }
    # 実行
    result = render_flowchart(document)
    # 検証
    assert "flowchart-sample" not in result
    assert "見本を選ぶ際に参照する。" not in result
    assert "見本の決め方" not in result
    assert "topic:見本" not in result


@pytest.mark.parametrize(
    ("document", "missing"),
    [
        pytest.param(
            {"items": [{"id": "overview", "name": "概要", "body": "見本を選ぶ。"}]},
            "name",
            id="name",
        ),
        pytest.param({"name": "見本の選び方"}, "items", id="items"),
        pytest.param({"name": "見本の選び方", "items": []}, "items", id="items_empty"),
        pytest.param(
            {"name": "見本の選び方", "items": [{"id": "flow-01", "body": "図"}]},
            r"items の 1 件目の name",
            id="item_name",
        ),
        pytest.param(
            {"name": "見本の選び方", "items": [{"id": "flow-01", "name": "判定フロー"}]},
            r"items の 1 件目の body",
            id="item_body",
        ),
    ],
)
def test_render_flowchart_when_required_missing(
    document: Mapping[object, object], missing: str
) -> None:
    """必須のキーが無い文書を誤りにする（異常系）。"""
    from flowchart_markdown import FlowchartDocumentError, render_flowchart

    # 実行・検証
    with pytest.raises(FlowchartDocumentError, match=missing):
        render_flowchart(document)
