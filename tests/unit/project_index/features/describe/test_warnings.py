from __future__ import annotations

import time
from typing import TYPE_CHECKING

from project_index.features.describe.source_checks import SourceChecks
from project_index.features.describe.warnings import collect_warnings
from project_index.main import build_handlers
from project_index.shared.settings import load_settings
from project_index.shared.source_access import SourceAccess
from tests.unit.project_index.conftest import NONE_NAV, SAMPLE_CONFIG

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.settings.types import SourceEntry, TerminalConfig
    from project_index.server.deps import Handlers

MISSING_FILES_CONFIG = (
    "name: a\n"
    'version: "0"\n'
    "documents:\n"
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
BROKEN_CONFIG = "name: b\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"


def _loaded_handlers(terminal: TerminalConfig) -> Handlers:
    """部品を本物で配線し、配信元を読んだ配線済みの関数を作る。"""
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    return handlers


def _wait_checked(handlers: Handlers) -> None:
    """裏の検査とリビジョンの書き出しが済むまで待つ（30 秒を超えたら AssertionError）。"""
    deadline = time.monotonic() + 30
    while handlers.checks.checking or handlers.snapshots.exporting:
        assert time.monotonic() < deadline, "待ち時間の上限を超えた"
        time.sleep(0.05)


def _access(
    source_id: str, access: str = "write", description: str = "", *, current: bool = False
) -> SourceAccess:
    """使える配信元の 1 行を作る。"""
    return SourceAccess(
        source_id=source_id,
        access=access,  # pyright: ignore[reportArgumentType]
        current=current,
        description=description,
    )


def test_collect_warnings(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`full` で同期のずれ・古い設定・配信していない配信元を並べる（正常系）。"""
    # 準備
    write_files(
        tmp_path / "a",
        {
            "project-index.yaml": MISSING_FILES_CONFIG,
            "schemas/files.schema.yaml": "title: file\ntype: object\n",
            "src/files.yaml": (
                "files:\n"
                "  - path: x.py\n"
                "  - path: y.py\n"
                "  - path: z.py\n"
                "    related:\n"
                "      - to: src/none.py\n"
            ),
            "src/z.py": "z = 1\n",
        },
    )
    write_files(tmp_path / "b", {"project-index.yaml": BROKEN_CONFIG})
    handlers = _loaded_handlers(
        make_terminal_config(
            sources=[
                make_entry(str(tmp_path / "a" / "project-index.yaml"), source_id="a"),
                make_entry(str(tmp_path / "b" / "project-index.yaml"), source_id="b"),
            ]
        )
    )
    # 実行
    result = collect_warnings(
        [_access("a")],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    # 検証
    assert len(result.warnings) == 4
    assert result.warnings[0].startswith("a: ")
    assert "2 件" in result.warnings[0]
    assert "check_project" in result.warnings[0]
    assert result.warnings[1].startswith("a: ")
    assert "1 件" in result.warnings[1]
    assert "check_project" in result.warnings[1]
    assert result.warnings[2].startswith("a: 設定のバージョンが古い")
    assert result.warnings[3].startswith("b: 配信していません")
    assert result.note is None
    assert result.omitted_sources is None


def test_collect_warnings_when_unavailable_source(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """使えない配信元の同期のずれは載せない（正常系）。"""
    # 準備
    handlers = _loaded_handlers(
        make_terminal_config(
            sources=[make_entry(str(make_source_dir("a", unindexed=1)), source_id="a")]
        )
    )
    # 実行
    full = collect_warnings(
        [],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    summary = collect_warnings(
        [],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert full.warnings == []
    assert summary.warnings == []
    assert summary.note is None
    assert summary.omitted_sources is None


def test_collect_warnings_when_alias_and_nav(
    make_alias_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`full` でエイリアスのキーの違反と nav の警告（正常系）。"""
    # 準備
    config = make_alias_source_dir("a", broken=True, none_nav=True)
    handlers = _loaded_handlers(
        make_terminal_config(sources=[make_entry(str(config), source_id="a")])
    )
    # 実行
    result = collect_warnings(
        [_access("a")],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    # 検証
    assert result.warnings[0] == (
        "a: 型に合わない共通のキーが 1 件あります（check_project で確認できます）"
    )
    assert result.warnings[1] == (
        "a: エイリアスのキーの違反が 1 件あります（check_project で確認できます）"
    )
    assert result.warnings[2].startswith("a: nav.tabs[1].items[0].auto.filter: none:")
    assert len(result.warnings) == 3


def test_collect_warnings_when_common_key_mismatch(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`full` で型に合わない共通のキーを同期のずれに載せる（正常系）。"""
    # 準備
    write_files(
        tmp_path / "a",
        {
            "project-index.yaml": SAMPLE_CONFIG,
            "schemas/rule.schema.yaml": "title: rule\ntype: object\n",
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\ntags: x\n",
            "docs/rule/doc-2.yaml": "id: doc-2\nname: 2024\n",
        },
    )
    handlers = _loaded_handlers(
        make_terminal_config(
            sources=[make_entry(str(tmp_path / "a" / "project-index.yaml"), source_id="a")]
        )
    )
    # 実行
    result = collect_warnings(
        [_access("a")],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    # 検証
    assert result.warnings == [
        "a: 型に合わない共通のキーが 2 件あります（check_project で確認できます）"
    ]


def test_collect_warnings_when_unchecked(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """まだ検査していない配信元は、同期のずれを載せない（正常系）。"""
    # 準備
    handlers = _loaded_handlers(
        make_terminal_config(
            sources=[make_entry(str(make_source_dir("a", unindexed=1)), source_id="a")]
        )
    )
    # 実行
    full = collect_warnings(
        [_access("a", current=True)],
        registry=handlers.registry,
        checks=SourceChecks(),
        terminal=handlers.terminal,
        mode="full",
    )
    summary = collect_warnings(
        [_access("a", current=True)],
        registry=handlers.registry,
        checks=SourceChecks(),
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert full.warnings == []
    assert summary.warnings == []
    assert summary.note is None


def test_collect_warnings_when_no_source_available(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """使える配信元が無くても、端末の設定の古さと配信していない配信元を載せる（正常系）。"""
    # 準備
    write_files(tmp_path / "b", {"project-index.yaml": BROKEN_CONFIG})
    handlers = _loaded_handlers(
        make_terminal_config(
            version="0",
            sources=[make_entry(str(tmp_path / "b" / "project-index.yaml"), source_id="b")],
        )
    )
    # 実行
    full = collect_warnings(
        [],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    summary = collect_warnings(
        [],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert len(full.warnings) == 2
    assert full.warnings[0].startswith("端末の設定: 設定のバージョンが古い")
    assert full.warnings[1].startswith("b: 配信していません")
    assert len(summary.warnings) == 2
    assert summary.warnings[0].startswith("端末の設定: 設定のバージョンが古い")
    assert summary.warnings[1].startswith("b: 配信していません")
    assert summary.note is None
    assert summary.omitted_sources is None


def test_collect_warnings_when_unknown_top_level_key(
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """端末の設定の知らないキーを 1 件にまとめて載せる（正常系）。"""
    # 準備
    terminal = make_terminal_config(unknown_keys=["mindstella", "prot"])
    handlers = _loaded_handlers(terminal)
    # 実行
    result = collect_warnings(
        [],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert len(result.warnings) == 1
    assert str(terminal.file) in result.warnings[0]
    assert "mindstella, prot" in result.warnings[0]


def test_collect_warnings_when_sqlite(
    make_sqlite_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`full` で SQLite の行の警告を 1 件ずつ並べる（正常系）。"""
    # 準備
    config = make_sqlite_source_dir("a")
    handlers = _loaded_handlers(
        make_terminal_config(sources=[make_entry(str(config), source_id="a")])
    )
    # 実行
    result = collect_warnings(
        [_access("a")],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="full",
    )
    # 検証
    assert len(result.warnings) == 2
    assert result.warnings[0].startswith("a: notes_db: ")
    assert result.warnings[1].startswith("a: missing_db: ")


def test_collect_warnings_when_summary(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`summary` で作業中の配信元の注意を 1 行にまとめ、作業中でない配信元の注意を省く（正常系）。"""
    # 準備
    config_a = make_source_dir("a", unindexed=1, version="0")
    config_a.write_text(config_a.read_text(encoding="utf-8") + NONE_NAV, encoding="utf-8")
    write_files(
        tmp_path / "b",
        {
            "project-index.yaml": MISSING_FILES_CONFIG.replace("name: a", "name: b"),
            "schemas/files.schema.yaml": "title: file\ntype: object\n",
            "src/files.yaml": "files:\n  - path: x.py\n  - path: y.py\n",
        },
    )
    write_files(tmp_path / "c", {"project-index.yaml": BROKEN_CONFIG.replace("name: b", "name: c")})
    handlers = _loaded_handlers(
        make_terminal_config(
            sources=[
                make_entry(str(config_a), source_id="a"),
                make_entry(str(tmp_path / "b" / "project-index.yaml"), source_id="b"),
                make_entry(str(tmp_path / "c" / "project-index.yaml"), source_id="c"),
            ]
        )
    )
    # 実行
    result = collect_warnings(
        [_access("a", current=True), _access("b")],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert len(result.warnings) == 2
    assert result.warnings[0].startswith(
        "a: 管理用の YAML に無いファイル 1・nav の警告 1・設定のバージョンが古い（0・読み込める "
    )
    assert result.warnings[1].startswith("c: 配信していません")
    assert result.note is not None
    assert result.note.startswith("ほかの配信元 1 件の注意を省きました。")
    assert result.omitted_sources == 1


def test_collect_warnings_when_summary_only_current(
    tmp_path: Path,
    make_sqlite_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`summary` で省いた配信元が無いときは、省いた数の文を落とした案内にする（正常系）。"""
    # 準備
    config = make_sqlite_source_dir("a")
    config.write_text(
        config.read_text(encoding="utf-8")
        + "  - id: specs\n    paths: [docs/spec/*.yaml]\n    schema: schemas/broken.yaml\n",
        encoding="utf-8",
    )
    (tmp_path / "a" / "schemas" / "broken.yaml").write_text("a: [\n", encoding="utf-8")
    handlers = _loaded_handlers(
        make_terminal_config(sources=[make_entry(str(config), source_id="a")])
    )
    # 実行
    result = collect_warnings(
        [_access("a", current=True)],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="summary",
    )
    # 検証
    assert result.warnings == ["a: SQLite の行の警告 2・除外した行 1"]
    assert (
        result.note == "1 件ごとの詳細は warnings: full、件数の内訳は check_project で確認できます"
    )
    assert result.omitted_sources is None


def test_collect_warnings_when_none(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`none` は注意も案内も返さない（正常系）。"""
    # 準備
    config = make_source_dir("a", unindexed=1)
    handlers = _loaded_handlers(
        make_terminal_config(version="0", sources=[make_entry(str(config), source_id="a")])
    )
    # 実行
    result = collect_warnings(
        [_access("a", current=True)],
        registry=handlers.registry,
        checks=handlers.checks,
        terminal=handlers.terminal,
        mode="none",
    )
    # 検証
    assert result.warnings == []
    assert result.note is None
    assert result.omitted_sources is None
