from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from project_index.features.admin.try_convert import try_convert

from project_index.features.admin.types import TryConvertRequest
from project_index.shared.errors import (
    ConverterNotDefinedError,
    ConvertScriptError,
    DocumentNotFoundError,
    ValidationFailedError,
)
from tests.unit.project_index.features.admin.conftest import (
    RULE_SCHEMA,
    admin_handlers,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.settings.types import (
        TerminalConfig,
    )


NOTES_CONFIG = (
    "name: notes\n"
    "documents:\n"
    "  - id: notes\n"
    "    paths: [docs/files.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


CONVERT_CONFIG = (
    "name: conv\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    converter: conv\n"
    "converters:\n"
    "  - id: conv\n"
    "    run: [python3, scripts/convert.py]\n"
)


def test_try_convert_when_converter_not_defined(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """変換を持たない種類を断る（異常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": NOTES_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/files.yaml": "files:\n  - path: a.md\n",
            "docs/a.md": "# A\n\n本文\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(path=str(tmp_path), file="docs/a.md")
    # 実行・検証
    with pytest.raises(ConverterNotDefinedError, match="converters"):
        try_convert(request, handlers=handlers)


def test_try_convert_when_script(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """配信元の変換スクリプトで変換する（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": CONVERT_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\n",
            "scripts/convert.py": "print('# converted')\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(path=str(tmp_path), file="docs/rule/doc-1.yaml")
    # 実行
    result = try_convert(request, handlers=handlers)
    # 検証
    assert result.converter == "scripts/convert.py"
    assert result.markdown.strip() == "# converted"
    assert list(handlers.converter.cache_dir.glob("*")) == []


def test_try_convert_when_outside(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """配信元の外を指す（異常系）。"""
    # 準備
    write_files(
        tmp_path / "ws",
        {"project-index.yaml": NOTES_CONFIG, "schemas/rule.schema.yaml": RULE_SCHEMA},
    )
    write_files(tmp_path, {"other.md": "# other\n"})
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(path=str(tmp_path / "ws"), file="../other.md")
    # 実行・検証
    with pytest.raises(DocumentNotFoundError):
        try_convert(request, handlers=handlers)


def test_try_convert_when_not_matched(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """どの種類にも当たらない（異常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": NOTES_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "README.txt": "text\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(path=str(tmp_path), file="README.txt")
    # 実行・検証
    with pytest.raises(DocumentNotFoundError):
        try_convert(request, handlers=handlers)


def test_try_convert_when_script_failed(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """変換スクリプトが失敗する（異常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": CONVERT_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\n",
            "scripts/convert.py": "import sys\nsys.exit(1)\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(path=str(tmp_path), file="docs/rule/doc-1.yaml")
    # 実行・検証
    with pytest.raises(ConvertScriptError):
        try_convert(request, handlers=handlers)


def test_try_convert_when_invalid_config(
    tmp_path: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """配信元の設定が違反する（異常系）。"""
    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = TryConvertRequest(
        path=str(tmp_path),
        file="docs/a.md",
        config=(
            "documents:\n  - id: notes\n    paths: [docs/*.md]\n"
            "    schema: schemas/rule.schema.yaml\n"
        ),
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError):
        try_convert(request, handlers=handlers)
