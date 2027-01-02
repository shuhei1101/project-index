import pytest

from project_index.features.write.replace import replace_in_body, replace_in_values
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip

CONTENT = "description: 旧語\nitems:\n  - text: 旧語と旧語\nnotes:\n  旧語: 旧語\ncount: 3\n"


def test_replace_in_values() -> None:
    """配下の文字列を置換し、キーは変えない（正常系）。"""
    # 準備
    content = load_roundtrip(CONTENT)
    # 実行
    count = replace_in_values(content, old="旧語", new="新語", fields=None, skip=["id"])
    # 検証
    assert content["description"] == "新語"
    assert content["items"][0]["text"] == "新語と新語"
    assert dict(content["notes"]) == {"旧語": "新語"}
    assert content["count"] == 3
    assert count == 4


def test_replace_in_values_when_fields() -> None:
    """項目を絞る（正常系）。"""
    # 準備
    content = load_roundtrip(CONTENT)
    # 実行
    count = replace_in_values(content, old="旧語", new="新語", fields=["items"], skip=["id"])
    # 検証
    assert content["items"][0]["text"] == "新語と新語"
    assert content["description"] == "旧語"
    assert dict(content["notes"]) == {"旧語": "旧語"}
    assert count == 2


def test_replace_in_values_when_skipped() -> None:
    """ID の列と body_file の列は置換しない（正常系）。"""
    # 準備
    content = load_roundtrip("id: 旧語-1\npath: 旧語.md\nname: 旧語\n")
    # 実行
    count = replace_in_values(content, old="旧語", new="新語", fields=None, skip=["id", "path"])
    # 検証
    assert content["id"] == "旧語-1"
    assert content["path"] == "旧語.md"
    assert content["name"] == "新語"
    assert count == 1


def test_replace_in_values_when_quote_styles() -> None:
    """引用符とブロックの種類を保ち、引用符なしの値は必要な場合のみ引用符を付ける（正常系）。"""
    # 準備
    content = load_roundtrip(
        "a: '旧語'\nb: \"旧語\"\nc: >-\n  旧語\nd: |-\n  旧語\ne: 旧語\nf: 旧語 です\ng: 7:02\n"
    )
    # 実行
    count = replace_in_values(content, old="旧語", new="7:02", fields=None, skip=["id"])
    # 検証
    assert dump_roundtrip(content) == (
        "a: '7:02'\nb: \"7:02\"\nc: >-\n  7:02\nd: |-\n  7:02\ne: '7:02'\nf: 7:02 です\ng: 7:02\n"
    )
    assert count == 6


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("# 旧語\n\n旧語と別の語\n", ("# 新語\n\n新語と別の語\n", 2), id="found"),
        pytest.param("# 別の語\n", ("# 別の語\n", 0), id="not_found"),
    ],
)
def test_replace_in_body(body: str, expected: tuple[str, int]) -> None:
    """本文の単語を全て置換する（正常系）。"""
    # 実行
    result = replace_in_body(body, old="旧語", new="新語")
    # 検証
    assert result == expected
