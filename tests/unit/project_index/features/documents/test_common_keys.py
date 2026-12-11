from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.common_keys import (
    mismatched_common_key_lines,
    mismatched_common_keys,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.types import Document


def test_mismatched_common_keys() -> None:
    """型に合わないキーを宣言の順に返却する（正常系）。"""
    # 準備
    metadata: dict[str, object] = {"port": "8080", "tags": "x", "id": "a", "name": 2024, "extra": 1}
    # 実行
    result = mismatched_common_keys(metadata)
    # 検証
    assert result == [("name", "int"), ("tags", "str"), ("port", "str")]


def test_mismatched_common_keys_when_matched() -> None:
    """型に合う値と None は返却しない（正常系）。"""
    # 準備
    metadata: dict[str, object] = {
        "id": "a",
        "name": None,
        "tags": ["x", {"name": "y"}],
        "port": 8080,
    }
    # 実行
    result = mismatched_common_keys(metadata)
    # 検証
    assert result == []


def test_mismatched_common_key_lines(make_document: Callable[..., Document]) -> None:
    """文書のパスの順に並べ、1 つの文書の中は宣言の順にする（正常系）。"""
    # 準備
    documents = [
        make_document(
            id="b", path="docs/b.yaml", metadata={"id": "b", "port": "8080", "tags": "x"}
        ),
        make_document(id="a", path="docs/a.yaml", metadata={"id": "a", "name": 2024}),
        make_document(id="c", path="docs/c.yaml", metadata={"id": "c", "name": "C"}),
    ]
    # 実行
    result = mismatched_common_key_lines(documents)
    # 検証
    assert result == ["rules: a: name（int）", "rules: b: tags（str）", "rules: b: port（str）"]
