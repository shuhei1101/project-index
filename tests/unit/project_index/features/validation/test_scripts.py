from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from project_index.features.validation.scripts import (
    batch_validator_input,
    parse_batch_validator_output,
    parse_validator_output,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.types import Document


def test_parse_validator_output() -> None:
    """違反の配列（正常系）。"""
    # 準備
    stdout = '[{"path": "links[0]", "rule": "無いリンク先", "fix": "x"}, "本文が空"]'
    # 実行
    result = parse_validator_output(stdout, validator_id="check-links")
    # 検証
    assert [violation.rule for violation in result] == [
        "check-links: 無いリンク先",
        "check-links: 本文が空",
    ]
    assert result[1].path == "$"


@pytest.mark.parametrize("stdout", ["", "[]\n"])
def test_parse_validator_output_when_empty(stdout: str) -> None:
    """合格（正常系）。"""
    # 実行
    result = parse_validator_output(stdout, validator_id="check-links")
    # 検証
    assert result == []


def test_parse_validator_output_when_invalid() -> None:
    """JSON でない出力（正常系）。"""
    # 実行
    result = parse_validator_output("ok", validator_id="check-links")
    # 検証
    assert len(result) == 1
    assert "配列の JSON ではありません" in result[0].rule


# batch_validator_input


def test_batch_validator_input(make_document: Callable[..., Document]) -> None:
    """文書の配列の JSON（正常系）。"""
    # 準備
    documents = [
        make_document(id="a", kind="rule", body="id: a\n"),
        make_document(id="b", kind="doc", body="id: b\n"),
    ]
    # 実行
    result = batch_validator_input(documents)
    # 検証
    assert json.loads(result) == [
        {"id": "a", "kind": "rule", "body": "id: a\n"},
        {"id": "b", "kind": "doc", "body": "id: b\n"},
    ]


# parse_batch_validator_output


def test_parse_batch_validator_output() -> None:
    """`index` で文書に振り分ける（正常系）。"""
    # 準備
    stdout = '[{"index": 1, "path": "name", "rule": "NG"}]'
    # 実行
    result = parse_batch_validator_output(stdout, validator_id="batch", count=3)
    # 検証
    assert result[0] == []
    assert result[2] == []
    assert [(violation.path, violation.rule) for violation in result[1]] == [("name", "batch: NG")]


@pytest.mark.parametrize("stdout", ["", "[]\n"])
def test_parse_batch_validator_output_when_empty(stdout: str) -> None:
    """合格（正常系）。"""
    # 実行
    result = parse_batch_validator_output(stdout, validator_id="batch", count=2)
    # 検証
    assert result == [[], []]


def test_parse_batch_validator_output_when_index_missing() -> None:
    """`index` を持たない・範囲外の違反は全ての文書の違反（正常系）。"""
    # 準備
    stdout = '[{"rule": "x"}, {"index": 5, "rule": "y"}, {"index": true, "rule": "z"}, "w"]'
    # 実行
    result = parse_batch_validator_output(stdout, validator_id="batch", count=2)
    # 検証
    expected = ["batch: x", "batch: y", "batch: z", "batch: w"]
    assert [violation.rule for violation in result[0]] == expected
    assert [violation.rule for violation in result[1]] == expected


def test_parse_batch_validator_output_when_invalid() -> None:
    """JSON でない出力は全ての文書の違反（正常系）。"""
    # 実行
    result = parse_batch_validator_output("ok", validator_id="batch", count=2)
    # 検証
    assert len(result) == 2
    for violations in result:
        assert len(violations) == 1
        assert "配列の JSON ではありません" in violations[0].rule
