from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.shared.hashing import blob_sha, content_hash, typed_hash, value_hash
from project_index.shared.yaml_io import load_yaml as load_yaml_value

if TYPE_CHECKING:
    from collections.abc import Sequence


def test_blob_sha() -> None:
    """Git と同じ値にする（正常系）。"""
    # 実行
    result = blob_sha(b"hello\n")
    # 検証
    assert result == "ce013625030ba8dba906f756967f9e9ca394464a"


@pytest.mark.parametrize(
    "texts",
    [
        pytest.param(["v: 2026-01-02", "v: '2026-01-02'"], id="date"),
        pytest.param(["a: 1\nb: 2", "b: 2\na: 1"], id="key_order"),
        pytest.param(["1: x", "'1': x"], id="key_type"),
        pytest.param(["a: &x [1]\nb: *x", "a: [1]\nb: [1]"], id="anchor"),
        pytest.param(["v: 1", "v: 1.0", "v: true"], id="number"),
    ],
)
def test_typed_hash_when_different(texts: Sequence[str]) -> None:
    """違う値は別のハッシュにする（正常系）。"""
    # 実行
    hashes = {typed_hash(load_yaml_value(text)) for text in texts}
    # 検証
    assert len(hashes) == len(texts)


def test_typed_hash_when_loaded_twice() -> None:
    """同じ YAML は同じハッシュにする（正常系）。"""
    # 準備
    text = "d: 2026-01-02\ns: !!set {b, a, c}\nx: &x [1, {k: v}]\ny: *x\n"
    # 実行
    first = typed_hash(load_yaml_value(text))
    second = typed_hash(load_yaml_value(text))
    # 検証
    assert first == second
    assert len(first) == 64


def test_content_hash() -> None:
    """文字列とバイト列で同じ（正常系）。"""
    # 実行
    from_text = content_hash("a")
    from_bytes = content_hash(b"a")
    # 検証
    assert from_text == "ca9781"
    assert from_bytes == "ca9781"


def test_value_hash() -> None:
    """キーの順によらない（正常系）。"""
    # 実行
    first = value_hash({"a": 1, "b": 2})
    second = value_hash({"b": 2, "a": 1})
    # 検証
    assert first == second
