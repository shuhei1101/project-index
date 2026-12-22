from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.parser import Parser

from project_index.shared import yaml_io as yaml_io_module
from project_index.shared.yaml_io import (
    FlowEntryWithoutValue,
    YamlLoadError,
    c_loader_available,
    dump_roundtrip,
    flow_entries_without_value,
    load_roundtrip,
    load_yaml,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def test_load_yaml() -> None:
    """素の値で読む（正常系）。"""
    # 準備
    text = "a: [1, 2]\n"
    # 実行
    result = load_yaml(text)
    # 検証
    assert result == {"a": [1, 2]}


def test_load_yaml_when_syntax_error() -> None:
    """構文の誤り（異常系）。"""
    # 準備
    text = "a: [1, 2\n"
    # 実行・検証
    with pytest.raises(YamlLoadError) as exc_info:
        load_yaml(text, file="x.yaml")
    assert exc_info.value.file == "x.yaml"
    assert exc_info.value.line == 1


def test_load_yaml_when_duplicate_key() -> None:
    """キーの重複（異常系）。"""
    # 準備
    text = "a: 1\na: 2\n"
    # 実行・検証
    with pytest.raises(YamlLoadError) as exc_info:
        load_yaml(text)
    assert "a" in exc_info.value.reason


def test_load_roundtrip() -> None:
    """コメントを保つ（正常系）。"""
    # 準備
    text = "# c\na: 1  # x\n"
    # 実行
    result = dump_roundtrip(load_roundtrip(text))
    # 検証
    assert result == "# c\na: 1  # x\n"


def test_load_roundtrip_when_quotes() -> None:
    """引用符の種類を保つ（正常系）。"""
    # 準備
    doc = load_roundtrip("version: '2020-12'\ntitle: \"A: b\"\nname: x\n")
    doc["name"] = "y"
    # 実行
    result = dump_roundtrip(doc)
    # 検証
    assert result == "version: '2020-12'\ntitle: \"A: b\"\nname: y\n"


def test_load_roundtrip_when_not_mapping() -> None:
    """最上位が配列（異常系）。"""
    # 準備
    text = "- 1\n"
    # 実行・検証
    with pytest.raises(YamlLoadError):
        load_roundtrip(text)


def test_dump_roundtrip() -> None:
    """改行を含む値をリテラルにする（正常系）。"""
    # 準備
    doc = CommentedMap({"a": "x\ny"})
    # 実行
    result = dump_roundtrip(doc)
    # 検証
    assert result == "a: |-\n  x\n  y\n"


def test_dump_roundtrip_when_original_unindented() -> None:
    """字下げ無しの配列を保つ（正常系）。"""
    # 準備
    original = "items:\n- key: k1\n  label: a\n"
    doc = load_roundtrip(original)
    doc["items"].append(CommentedMap({"key": "k2", "label": "b"}))
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == "items:\n- key: k1\n  label: a\n- key: k2\n  label: b\n"


def test_dump_roundtrip_when_original_indented() -> None:
    """2 文字の字下げの配列を保つ（正常系）。"""
    # 準備
    original = "items:\n  - key: k1\n    label: a\n"
    doc = load_roundtrip(original)
    doc["items"].append(CommentedMap({"key": "k2", "label": "b"}))
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == "items:\n  - key: k1\n    label: a\n  - key: k2\n    label: b\n"


def test_dump_roundtrip_when_original_without_sequence() -> None:
    """配列の無い元の文字列は既定の字下げ（正常系）。"""
    # 準備
    original = "a: 1\n"
    doc = load_roundtrip(original)
    doc["items"] = [CommentedMap({"key": "k1", "label": "a"})]
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == "a: 1\nitems:\n  - key: k1\n    label: a\n"


def test_load_yaml_when_unreadable_by_c() -> None:
    """C の解析で読めない YAML を Python 実装で読み直す（正常系）。"""
    # 準備
    text = "tags: [scope:a, topic:b]\n"
    # 実行
    result = load_yaml(text)
    # 検証
    assert result == {"tags": ["scope:a", "topic:b"]}


@pytest.mark.skipif(not c_loader_available(), reason="C の解析を使用できない環境")
def test_load_yaml_when_c(monkeypatch: pytest.MonkeyPatch) -> None:
    """C の解析で読む（正常系）。"""
    # 準備
    calls: list[str] = []
    real: Callable[..., None] = vars(Parser)["__init__"]

    def counting(self: Parser, *args: object, **kwargs: object) -> None:
        calls.append("parser")
        real(self, *args, **kwargs)

    monkeypatch.setattr(Parser, "__init__", counting)
    # 実行
    result = load_yaml("a: [1, 2]\n")
    # 検証
    assert result == {"a": [1, 2]}
    assert calls == []


def test_c_loader_available() -> None:
    """依存を入れた環境では使用できる（正常系）。"""
    # 実行
    result = yaml_io_module.c_loader_available()
    # 検証
    assert result is True


def test_dump_roundtrip_when_flow_style_preserved() -> None:
    """変えていないフロー形式のコレクションを元の文字列のまま書く（正常系）。"""
    # 準備
    original = "a: 1\nitems: [{title: 導入, note: 母が 2,000 万円}]\nparts: [{title: 導入}]\nq: {k: v, z: }\n"
    doc = load_roundtrip(original)
    doc["a"] = 2
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == (
        "a: 2\nitems: [{title: 導入, note: 母が 2,000 万円}]\nparts: [{title: 導入}]\nq: {k: v, z: }\n"
    )


def test_dump_roundtrip_when_flow_value_changed() -> None:
    """値を変えたフロー形式のコレクションだけを書き直す（正常系）。"""
    # 準備
    original = "tags: [a, b]\nparts: [{title: 導入}]\n"
    doc = load_roundtrip(original)
    doc["tags"].append("c")
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == "tags: [a, b, c]\nparts: [{title: 導入}]\n"


def test_dump_roundtrip_when_flow_text_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """元の文字列と同じフロー形式のコレクションは、値を読まずに残す（正常系）。"""
    # 準備
    original = "a: 1\ntags: [x, y]\nparts: {k: v}\n"
    doc = load_roundtrip(original)
    doc["a"] = 2
    calls: list[str] = []

    def recording(text: str, *, file: str | None = None) -> object:
        calls.append(text)
        return load_yaml(text, file=file)

    monkeypatch.setattr(yaml_io_module, "load_yaml", recording)
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == "a: 2\ntags: [x, y]\nparts: {k: v}\n"
    assert calls == []


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        pytest.param(
            "a: 1\ntags: &t [x ,y]\nother: *t\n",
            "a: 2\ntags: &t [x ,y]\nother: *t\n",
            id="same_length",
        ),
        pytest.param(
            "a: 1\ntags: &t [x,y,z]\nother: *t\n",
            "a: 2\ntags: &t [x,y,z]\nother: *t\n",
            id="different_length",
        ),
    ],
)
def test_dump_roundtrip_when_flow_aliased(original: str, expected: str) -> None:
    """別の項目がエイリアスで参照するフロー形式のコレクションを、1 回だけ元の文字列に戻す（正常系）。"""
    # 準備
    doc = load_roundtrip(original)
    doc["a"] = 2
    # 実行
    result = dump_roundtrip(doc, original=original)
    # 検証
    assert result == expected


def test_flow_entries_without_value() -> None:
    """`,` で分かれたキーを見つける（正常系）。"""
    # 準備
    text = "items: [{title: 導入, note: 母が 2,000 万円を失った}]\n"
    # 実行
    result = flow_entries_without_value(text)
    # 検証
    assert len(result) == 1
    assert isinstance(result[0], FlowEntryWithoutValue)
    assert result[0].path == ("items", 0, "000 万円を失った")
    assert result[0].line == 1


def test_flow_entries_without_value_when_null_written() -> None:
    """`:` を付けた値の無いエントリと引用符つきの値は集めない（正常系）。"""
    # 準備
    text = 'q: {k: v, z: , y: null}\nitems: [{note: "2,000 円"}]\nblock:\n  z:\n'
    # 実行
    result = flow_entries_without_value(text)
    # 検証
    assert result == []


def test_flow_entries_without_value_when_syntax_error() -> None:
    """構文の誤り（異常系）。"""
    # 準備
    text = "a: {b\n"
    # 実行・検証
    with pytest.raises(YamlLoadError) as exc_info:
        flow_entries_without_value(text, file="x.yaml")
    assert exc_info.value.file == "x.yaml"
