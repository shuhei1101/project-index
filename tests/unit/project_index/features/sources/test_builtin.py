from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.builtin import load_builtin_source

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import SourceEntry, TerminalConfig

# リポジトリに同梱する、組み込みの配信元が差し替えるスキーマ
BUILTIN_SCHEMA_FILE = (
    Path(__file__).resolve().parents[5] / "schemas" / "builtin-document.schema.yaml"
)

# knowledge のスキーマを参照する 4 つの行（取り出す 3 つの行は、組み込みの配信元の並びと違う順）
CLONE_CONFIG = """\
version: "3"
name: project-index
documents:
  - id: src
    paths: [src/files.yaml]
    schema: {source: knowledge, path: schemas/knowledge-files.schema.yaml, ref: v14.1.0}
    records: files
    body_file: path
  - id: flowchart
    paths: [docs/flowchart/*.yaml]
    schema: {source: knowledge, path: schemas/flowchart.schema.yaml, ref: v14.1.0}
  - id: guide
    paths: [docs/guide/*/*.yaml]
    schema: {source: knowledge, path: schemas/guide.schema.yaml, ref: v14.1.0}
    validators: [check]
    converter: guide-markdown
    after_write: [build]
  - id: agent_flow
    paths: [docs/agent-flow/*.yaml]
    schema: {source: knowledge, path: schemas/design/agent_flow.schema.yaml, ref: v14.1.0}
validators:
  - id: check
    run: [python3, scripts/check.py]
converters:
  - id: guide-markdown
    run: [python3, scripts/guide_markdown.py]
generators:
  - id: build
    run: [python3, scripts/build.py]
"""

SRC_ONLY_CONFIG = """\
version: "3"
name: project-index
documents:
  - id: src
    paths: [src/files.yaml]
    schema: templates/files.schema.yaml
    records: files
    body_file: path
"""

FLOWCHART_MISSING_CONFIG = """\
version: "3"
name: project-index
documents:
  - id: guide
    paths: [docs/guide/*/*.yaml]
    schema: {source: knowledge, path: schemas/guide.schema.yaml, ref: v14.1.0}
  - id: agent_flow
    paths: [docs/agent-flow/*.yaml]
    schema: {source: knowledge, path: schemas/design/agent_flow.schema.yaml, ref: v14.1.0}
"""

FLOWCHART_OUTSIDE_CONFIG = f"""\
{FLOWCHART_MISSING_CONFIG}\
  - id: flowchart
    paths: [../flowchart/*.yaml]
    schema: {{source: knowledge, path: schemas/flowchart.schema.yaml, ref: v14.1.0}}
"""


def test_load_builtin_source(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """3 つの行だけの読み取りだけの配信元を作る（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(
        clone,
        {
            "project-index.yaml": CLONE_CONFIG,
            "schemas/builtin-document.schema.yaml": BUILTIN_SCHEMA_FILE.read_text(encoding="utf-8"),
            "docs/guide/導入/guide-a.yaml": "id: guide-a\nname: 導入する\n",
            "docs/agent-flow/flow-a.yaml": "id: flow-a\ntitle: 登録する手順\n",
            "docs/flowchart/flowchart-a.yaml": "id: flowchart-a\nname: 選び方\n",
        },
    )
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert reason is None
    assert served is not None
    assert served.id == "project-index"
    assert [
        (row.id, row.schema_path, row.validators, row.converter, row.after_write)
        for row in served.config.documents
    ] == [
        ("guide", "schemas/builtin-document.schema.yaml", [], None, []),
        ("agent_flow", "schemas/builtin-document.schema.yaml", [], None, []),
        ("flowchart", "schemas/builtin-document.schema.yaml", [], None, []),
    ]
    assert served.scope_read == []
    assert served.scope_write == []
    assert served.outside_read is True
    assert served.storage == "disk"
    assert served.builtin is True


def test_load_builtin_source_when_registered(
    tmp_path: Path,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """project-index の行があれば加えない（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    entry = make_entry(
        str(tmp_path / "other" / "project-index.yaml"), source_id="project-index", enabled=False
    )
    terminal = make_terminal_config(clone=clone, sources=[entry])
    # 実行
    result = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert result == (None, None)
    assert not clone.exists()


def test_load_builtin_source_when_config_missing(
    tmp_path: Path,
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """クローンに設定が無い（異常系）。"""
    # 準備
    clone = tmp_path / "clone"
    clone.mkdir()
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert reason is not None
    assert str(clone / "project-index.yaml") in reason


def test_load_builtin_source_when_row_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """取り出す行が 1 つも無い（異常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(clone, {"project-index.yaml": SRC_ONLY_CONFIG})
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert reason is not None
    assert "guide" in reason
    assert "agent_flow" in reason
    assert "flowchart" in reason


def test_load_builtin_source_when_row_partially_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """取り出す行の一部だけが無い（異常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(clone, {"project-index.yaml": FLOWCHART_MISSING_CONFIG})
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert reason is not None
    assert "flowchart" in reason
    assert "guide" not in reason
    assert "agent_flow" not in reason


def test_load_builtin_source_when_schema_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """クローンに差し替えるスキーマが無い（異常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(clone, {"project-index.yaml": CLONE_CONFIG})
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert reason is not None
    assert "schemas/builtin-document.schema.yaml" in reason


def test_load_builtin_source_when_row_excluded(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """取り出した行の一部のみに違反がある（異常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(
        clone,
        {
            "project-index.yaml": FLOWCHART_OUTSIDE_CONFIG,
            "schemas/builtin-document.schema.yaml": BUILTIN_SCHEMA_FILE.read_text(encoding="utf-8"),
        },
    )
    terminal = make_terminal_config(clone=clone, sources=[])
    # 実行
    served, reason = load_builtin_source(terminal, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert reason is not None
    assert "documents[2].paths[0]" in reason
    assert "../flowchart/*.yaml" in reason
