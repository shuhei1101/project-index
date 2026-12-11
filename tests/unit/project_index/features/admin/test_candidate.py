from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from project_index.features.admin.candidate import load_candidate

from project_index.shared.errors import (
    ConfigNotFoundError,
    ConfigParseError,
)
from tests.unit.project_index.features.admin.conftest import (
    RULE_SCHEMA,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_load_candidate(make_source_dir: Callable[..., Path]) -> None:
    """フォルダから設定を読む（正常系）。"""
    # 準備
    config = make_source_dir("alpha")
    # 実行
    candidate = load_candidate(str(config.parent), config=None)
    # 検証
    assert candidate.source is not None
    assert candidate.source.id == "alpha"
    assert candidate.source.root == config.parent
    assert candidate.violations == []


def test_load_candidate_when_config_text(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """書く前の設定の相対パスを配信元のフォルダから解く（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {"schemas/rule.schema.yaml": RULE_SCHEMA, "docs/rule/doc-1.yaml": "id: doc-1\n"},
    )
    config_text = (
        "name: draft\n"
        "documents:\n"
        "  - id: rules\n"
        "    paths: [docs/rule/*.yaml]\n"
        "    schema: schemas/rule.schema.yaml\n"
    )
    # 実行
    candidate = load_candidate(str(tmp_path), config=config_text)
    # 検証
    assert candidate.source is not None
    assert candidate.source.root == tmp_path
    assert not (tmp_path / "project-index.yaml").exists()


def test_load_candidate_when_legacy_config(make_source_dir: Callable[..., Path]) -> None:
    """移行の間の dev-docs.yaml を読む（正常系）。"""
    # 準備
    config = make_source_dir("alpha")
    legacy = config.with_name("dev-docs.yaml")
    config.rename(legacy)
    # 実行
    candidate = load_candidate(str(legacy.parent), config=None)
    # 検証
    assert candidate.source is not None
    assert candidate.source.id == "alpha"
    # project-index.yaml を置くと、そちらを読む
    config.write_text(
        legacy.read_text(encoding="utf-8").replace("alpha", "beta", 1), encoding="utf-8"
    )
    renamed = load_candidate(str(legacy.parent), config=None)
    assert renamed.source is not None
    assert renamed.source.id == "beta"


def test_load_candidate_when_not_found(tmp_path: Path) -> None:
    """設定が無い（異常系）。"""
    # 実行・検証
    with pytest.raises(ConfigNotFoundError):
        load_candidate(str(tmp_path), config=None)


def test_load_candidate_when_parse_error(tmp_path: Path) -> None:
    """YAML として読めない（異常系）。"""
    # 実行・検証
    with pytest.raises(ConfigParseError):
        load_candidate(str(tmp_path), config="name: [")
