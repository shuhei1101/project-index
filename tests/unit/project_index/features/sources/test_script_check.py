from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.sources.script_check import check_scripts

from project_index.features.sources.types import (
    ScriptEntry,
    SourceConfig,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_check_scripts(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """全て実行できる（正常系）。"""
    # 準備
    write_files(tmp_path, {"scripts/c.py": "print('x')\n"})
    config = make_source_config(converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])])
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert result == []


def test_check_scripts_when_missing(
    tmp_path: Path, make_source_config: Callable[..., SourceConfig]
) -> None:
    """スクリプトが無い（正常系）。"""
    # 準備
    config = make_source_config(
        converters=[ScriptEntry(id="c", run=["python3", "scripts/none.py"])]
    )
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert [v.path for v in result] == ["converters[0]"]
    assert "scripts/none.py" in result[0].rule
