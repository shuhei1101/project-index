"""scripts/guide_markdown.py の単体テスト。"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

# --- 手順書の変換 ---


def test_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """標準入力の手順書を Markdown にする（正常系）。"""
    from guide_markdown import main

    # 準備
    text = """\
id: guide-sample
name: 見本を導入する
lead: |-
  見本を端末に入れます。
mechanism:
  diagram: |-
    構成図
steps:
  - body: 見本を入れる。
"""
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    # 実行
    result = main([])
    # 検証
    assert result == 0
    assert (
        capsys.readouterr().out
        == """\
# 見本を導入する

見本を端末に入れます。

## 仕組み

構成図

## 手順

<!-- steps -->

1. 見本を入れる。

<!-- /steps -->
"""
    )


def test_main_when_invalid_yaml(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """YAML として読み込めない入力を誤りにする（異常系）。"""
    from guide_markdown import main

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
    from guide_markdown import main

    # 準備
    monkeypatch.setattr("sys.stdin", io.StringIO("- name: 見本を導入する\n"))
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
    from guide_markdown import main

    # 準備
    def _raise(document: Mapping[object, object]) -> str:
        """想定していない例外を送出する。"""
        msg = f"想定していない例外: {document['name']}"
        raise RuntimeError(msg)

    monkeypatch.setattr("sys.stdin", io.StringIO("name: 見本を導入する\n"))
    monkeypatch.setattr("guide_markdown.render_guide", _raise)
    # 実行
    result = main([])
    # 検証
    assert result == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" in captured.err
    assert "想定していない例外: 見本を導入する" in captured.err


# --- 手順書の描画 ---


def test_render_guide() -> None:
    """全てのセクションをテンプレートの順に並べる（正常系）。"""
    from guide_markdown import render_guide

    # 準備
    document: Mapping[object, object] = {
        "related": [{"to": "guide-other", "type": "references", "when": "続けて設定する場合"}],
        "troubleshooting": [{"problem": "見本が開かない", "solution": "見本を入れ直す"}],
        "tips": [
            {"title": "元に戻す方法", "body": "見本を削除します。"},
            {"title": "見本を更新する", "body": "見本を入れ直します。"},
        ],
        "steps": [{"body": "見本を入れる。"}, {"body": "見本を開く。"}],
        "prerequisites": [{"item": "uv", "description": "端末に入っている"}],
        "mechanism": {"body": "構成図の補足", "diagram": "構成図"},
        "lead": "見本を端末に入れます。",
        "name": "見本を導入する",
    }
    # 実行
    result = render_guide(document)
    # 検証
    assert (
        result
        == """\
# 見本を導入する

見本を端末に入れます。

## 仕組み

構成図

構成図の補足

## 前提

<!-- table: {"kind": "data"} -->

| 項目 | 説明 |
| --- | --- |
| uv | 端末に入っている |

<!-- /table -->

## 手順

<!-- steps -->

1. 見本を入れる。

2. 見本を開く。

<!-- /steps -->

## Tips

### 元に戻す方法

見本を削除します。

### 見本を更新する

見本を入れ直します。

## トラブルシューティング

<!-- table: {"kind": "data"} -->

| 問題 | 対処 |
| --- | --- |
| 見本が開かない | 見本を入れ直す |

<!-- /table -->

## 関連

- [guide-other](id:guide-other): 続けて設定する場合
"""
    )


@pytest.mark.parametrize(
    "optional",
    [
        pytest.param({}, id="missing"),
        pytest.param(
            {"prerequisites": [], "tips": [], "troubleshooting": [], "related": []}, id="empty"
        ),
    ],
)
def test_render_guide_when_optional_missing(optional: Mapping[object, object]) -> None:
    """無いキーと 0 件の配列の見出しを出力しない（正常系）。"""
    from guide_markdown import render_guide

    # 準備
    document: Mapping[object, object] = {
        "name": "見本を導入する",
        "lead": "見本を端末に入れます。",
        "mechanism": {"diagram": "構成図"},
        "steps": [{"body": "見本を入れる。"}],
        **optional,
    }
    # 実行
    result = render_guide(document)
    # 検証
    assert (
        result
        == """\
# 見本を導入する

見本を端末に入れます。

## 仕組み

構成図

## 手順

<!-- steps -->

1. 見本を入れる。

<!-- /steps -->
"""
    )


def test_render_guide_when_related_without_when() -> None:
    """`when` の無い関連を ID のみの行にする（正常系）。"""
    from guide_markdown import render_guide

    # 準備
    document: Mapping[object, object] = {
        "name": "見本を導入する",
        "lead": "見本を端末に入れます。",
        "mechanism": {"diagram": "構成図"},
        "steps": [{"body": "見本を入れる。"}],
        "related": [{"to": "guide-other", "type": "references"}],
    }
    # 実行
    result = render_guide(document)
    # 検証
    assert result.endswith("## 関連\n\n- [guide-other](id:guide-other)\n")


def test_render_guide_when_metadata() -> None:
    """メタデータを出力しない（正常系）。"""
    from guide_markdown import render_guide

    # 準備
    document: Mapping[object, object] = {
        "id": "guide-sample",
        "tags": [{"name": "topic:見本", "main": True}],
        "visibility": "public",
        "last_reviewed": "2026-12-22",
        "name": "見本を導入する",
        "lead": "見本を端末に入れます。",
        "mechanism": {"diagram": "構成図"},
        "steps": [{"body": "見本を入れる。"}],
    }
    # 実行
    result = render_guide(document)
    # 検証
    assert "guide-sample" not in result
    assert "topic:見本" not in result
    assert "public" not in result
    assert "2026-12-22" not in result


@pytest.mark.parametrize(
    ("document", "missing"),
    [
        pytest.param(
            {
                "lead": "見本を端末に入れます。",
                "mechanism": {"diagram": "構成図"},
                "steps": [{"body": "見本を入れる。"}],
            },
            "name",
            id="name",
        ),
        pytest.param(
            {
                "name": "見本を導入する",
                "mechanism": {"diagram": "構成図"},
                "steps": [{"body": "見本を入れる。"}],
            },
            "lead",
            id="lead",
        ),
        pytest.param(
            {
                "name": "見本を導入する",
                "lead": "見本を端末に入れます。",
                "steps": [{"body": "見本を入れる。"}],
            },
            "mechanism",
            id="mechanism",
        ),
        pytest.param(
            {
                "name": "見本を導入する",
                "lead": "見本を端末に入れます。",
                "mechanism": {"body": "構成図の補足"},
                "steps": [{"body": "見本を入れる。"}],
            },
            r"mechanism\.diagram",
            id="diagram",
        ),
        pytest.param(
            {
                "name": "見本を導入する",
                "lead": "見本を端末に入れます。",
                "mechanism": {"diagram": "構成図"},
            },
            "steps",
            id="steps",
        ),
        pytest.param(
            {
                "name": "見本を導入する",
                "lead": "見本を端末に入れます。",
                "mechanism": {"diagram": "構成図"},
                "steps": [],
            },
            "steps",
            id="steps_empty",
        ),
    ],
)
def test_render_guide_when_required_missing(
    document: Mapping[object, object], missing: str
) -> None:
    """必須のキーが無い手順書を誤りにする（異常系）。"""
    from guide_markdown import GuideDocumentError, render_guide

    # 実行・検証
    with pytest.raises(GuideDocumentError, match=missing):
        render_guide(document)


# --- 手順の描画 ---


def test_render_steps() -> None:
    """コードブロックを含む手順を番号の中に入れる（正常系）。"""
    from guide_markdown import render_steps

    # 準備
    steps: list[dict[object, object]] = [
        {"body": "見本を入れる。\n\n```bash\nuv sync\n```"},
        {"body": "見本を開く。"},
    ]
    # 実行
    result = render_steps(steps)
    # 検証
    assert (
        result
        == """\
<!-- steps -->

1. 見本を入れる。

   ```bash
   uv sync
   ```

2. 見本を開く。

<!-- /steps -->"""
    )


def test_render_steps_when_ten() -> None:
    """番号の桁に合わせて字下げする（正常系）。"""
    from guide_markdown import render_steps

    # 準備
    steps: list[dict[object, object]] = [{"body": "1 行目\n2 行目"}] * 10
    # 実行
    result = render_steps(steps)
    # 検証
    assert "\n\n9. 1 行目\n   2 行目\n\n10. 1 行目\n    2 行目\n\n" in result


def test_render_steps_when_body_missing() -> None:
    """本文の無い手順を誤りにする（異常系）。"""
    from guide_markdown import GuideDocumentError, render_steps

    # 準備
    steps: list[dict[object, object]] = [{"body": "見本を入れる。"}, {"title": "本文の無い手順"}]
    # 実行・検証
    with pytest.raises(GuideDocumentError, match="2"):
        render_steps(steps)


# --- 表の描画 ---


def test_render_table() -> None:
    """指定した列の並びで表にする（正常系）。"""
    from guide_markdown import render_table

    # 準備
    rows: list[dict[object, object]] = [
        {"description": "端末に入っている", "item": "uv"},
        {"item": "クローン"},
    ]
    # 実行
    result = render_table(rows, {"item": "項目", "description": "説明"})
    # 検証
    assert (
        result
        == """\
<!-- table: {"kind": "data"} -->

| 項目 | 説明 |
| --- | --- |
| uv | 端末に入っている |
| クローン | - |

<!-- /table -->"""
    )


def test_render_table_when_escaped() -> None:
    """セルの `|` と改行を置き換える（正常系）。"""
    from guide_markdown import render_table

    # 準備
    rows: list[dict[object, object]] = [{"item": "a|b", "description": "1 行目\n2 行目\n"}]
    # 実行
    result = render_table(rows, {"item": "項目", "description": "説明"})
    # 検証
    assert "| a\\|b | 1 行目<br>2 行目 |\n" in result
