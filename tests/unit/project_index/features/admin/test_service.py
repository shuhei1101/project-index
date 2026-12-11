from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from project_index.features.admin.service import (
    _load_candidate,
    _source_states,
    check_project,
    get_status,
    reload_config,
    try_convert,
    version_state,
)
from project_index.features.admin.types import CheckProjectRequest, TryConvertRequest
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.types import (
    SourceEntry,
    TerminalConfig,
    TerminalConfigInvalidError,
)
from project_index.features.sources import registry as registry_module
from project_index.features.sources.registry import SourceRegistry
from project_index.main import build_handlers
from project_index.shared.errors import (
    ConfigNotFoundError,
    ConfigParseError,
    ConverterNotDefinedError,
    ConvertScriptError,
    DocumentNotFoundError,
    ValidationFailedError,
)
from project_index.shared.settings import load_settings
from tests.unit.project_index.conftest import SAMPLE_CONFIG, SAMPLE_SCHEMA
from tests.unit.project_index.features.admin.conftest import (
    RULE_SCHEMA,
    admin_handlers,
    wait_checked,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import SyncReport
    from project_index.features.settings.types import SourceStatus
    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers


BROKEN_CONFIG = "name: {name}\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"
NOTES_CONFIG = (
    "name: notes\n"
    "documents:\n"
    "  - id: notes\n"
    "    paths: [docs/files.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
EMPTY_NOTES_CONFIG = (
    "name: empty\n"
    "documents:\n"
    "  - id: notes\n"
    "    paths: [notes/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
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
SCRIPT_MISSING_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "converters:\n"
    "  - id: conv\n"
    "    run: [python3, scripts/missing.py]\n"
)
FILES_ROW_CONFIG = (
    "name: files\n"
    "documents:\n"
    "  - id: docs\n"
    "    paths: [files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
FILES_SCHEMA_TEMPLATE = Path(__file__).parents[5] / "templates" / "files.schema.yaml"


def test_get_status(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """配信中・検証で外した・無効の配信元を並べる（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    write_files(tmp_path / "broken", {"project-index.yaml": BROKEN_CONFIG.format(name="broken")})
    off = make_source_dir("off")
    handlers = admin_handlers(
        make_terminal_config,
        make_entry(str(alpha), source_id="alpha"),
        make_entry(str(tmp_path / "broken" / "project-index.yaml"), source_id="broken"),
        make_entry(str(off), source_id="off", enabled=False),
        port=8790,
        listen_port=8790,
    )
    handlers.restart.running_commit = "5fd0f9a0123456789abcdef0123456789abcdef0"
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.address == "http://127.0.0.1:8790/"
    assert status.commit == "5fd0f9a0123456789abcdef0123456789abcdef0"
    assert [(item.id, item.status) for item in status.sources] == [
        ("alpha", "serving"),
        ("broken", "not_served"),
        ("off", "disabled"),
    ]
    assert status.sources[0].sync is not None
    assert status.sources[0].sync.unindexed_files == 1
    assert status.sources[1].sync is None
    assert status.sources[2].sync is None


def _no_check(source_id: str) -> None:
    """検査の結果を持たない偽物。"""
    del source_id


def test_get_status_when_running(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """実行中の要求を返す（正常系）。"""
    # 準備
    sample = make_source_dir("sample")
    handlers = admin_handlers(make_terminal_config, make_entry(str(sample), source_id="sample"))
    # 実行
    with handlers.slots.request("write_docs", sources=["sample"]):
        status = get_status(handlers)
    # 検証
    assert [(item.tool, item.sources, item.executor) for item in status.running] == [
        ("write_docs", ["sample"], "docs")
    ]


def test_get_status_when_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
    make_handlers: Callable[..., Handlers],
) -> None:
    """読み込み中は配信元を待たずに、読み込み済みの行と loading の行を返す（正常系）。"""
    # 準備
    entered = threading.Event()
    release = threading.Event()

    def load_source(
        entry: SourceEntry,
        *,
        index: int,
        lookup: object,
        unit: object = None,
        exclusion_check: object,
    ) -> tuple[ServedSource, SourceStatus]:
        del lookup
        if entry.id == "beta":
            entered.set()
            release.wait(timeout=5)
        return make_served_source(id=entry.id), make_status(entry.id, index)

    monkeypatch.setattr(registry_module, "load_source", load_source)
    terminal = make_terminal_config(
        sources=[
            make_entry("/tmp/alpha/project-index.yaml", source_id="alpha"),
            make_entry("/tmp/beta/project-index.yaml", source_id="beta"),
        ]
    )
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    worker = threading.Thread(target=registry.load, args=(terminal,))
    worker.start()
    entered.wait(timeout=5)
    registry._rows_done[0].wait(timeout=5)
    handlers = make_handlers(
        terminal=terminal,
        registry=registry,
        checks=SimpleNamespace(checking=False, get=_no_check),
        snapshots=SimpleNamespace(exporting=False),
    )
    # 実行
    status = get_status(handlers)
    release.set()
    worker.join(timeout=5)
    # 検証
    assert status.loading is True
    assert [(source.id, source.status) for source in status.sources] == [
        ("alpha", "serving"),
        ("beta", "loading"),
    ]


def test_get_status_when_port_env(
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """PROJECT_INDEX_PORT のポートをアドレスに使う（正常系）。"""
    # 準備
    handlers = admin_handlers(make_terminal_config, listen_port=8799)
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.address == "http://127.0.0.1:8799/"


def test_reload_config(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """追加・削除・配信していない配信元を返す（正常系）。"""
    # 準備
    paths = {name: make_source_dir(name) for name in ("a", "b", "c")}
    write_files(tmp_path / "d", {"project-index.yaml": BROKEN_CONFIG.format(name="d")})
    paths["d"] = tmp_path / "d" / "project-index.yaml"
    rows = {name: {"id": name, "config": str(path)} for name, path in paths.items()}
    handlers = make_real_handlers(write_settings([rows["a"], rows["b"]]))
    write_settings([rows["b"], rows["c"], rows["d"]])
    # 実行
    result = reload_config(handlers)
    # 検証
    assert result.added == ["c"]
    assert result.removed == ["a"]
    assert [item.id for item in result.not_served] == ["d"]
    assert [item.id for item in result.sources] == ["b", "c", "d"]


def test_reload_config_when_invalid(
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """端末の設定が違反する（異常系）。"""
    # 準備
    row = {"id": "a", "config": str(make_source_dir("a"))}
    handlers = make_real_handlers(write_settings([row]))
    before = handlers.registry.statuses()
    write_settings([row], port="abc")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError):
        reload_config(handlers)
    assert handlers.registry.statuses() == before


def test_reload_config_when_checked_before_response(
    make_source_dir: Callable[..., Path],
    write_settings: Callable[..., Path],
    make_real_handlers: Callable[[Path], Handlers],
) -> None:
    """応答を組み立てる前に裏の検査が済んでも、再読み込みした配信元の `sync` を持たない（正常系）。"""
    # 準備
    from dataclasses import replace

    row = {"id": "a", "config": str(make_source_dir("a"))}
    handlers = make_real_handlers(write_settings([row]))
    wait_checked(handlers)
    reload_sources = handlers.reload_sources

    def reload_and_wait(terminal: TerminalConfig) -> list[SourceStatus]:
        statuses = reload_sources(terminal)
        wait_checked(handlers)
        return statuses

    handlers = replace(handlers, reload_sources=reload_and_wait)
    # 実行
    result = reload_config(handlers)
    # 検証
    assert handlers.checks.get("a") is not None
    assert [(item.id, item.sync) for item in result.sources] == [("a", None)]


def test_check_project(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """違反が無い配信元の同期の件数と内訳を返す（正常系）。"""
    # 準備
    config = make_source_dir("alpha", unindexed=1)
    handlers = admin_handlers(make_terminal_config, make_entry(str(config), source_id="reg"))
    request = CheckProjectRequest(path=str(config.parent))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert result.registered_id == "reg"
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.unindexed_files == 1
    assert len(result.sync.items) == 1


def test_check_project_when_common_key_mismatch(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """型に合わない共通のキーを同期のずれに数え、違反にしない（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": SAMPLE_CONFIG,
            "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
            "docs/rule/doc-1.yaml": 'id: doc-1\nname: 文書 1\nport: "8080"\n',
        },
    )
    handlers = admin_handlers(
        make_terminal_config, make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    )
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.mismatched_common_keys == 1
    assert [(item.kind, item.path) for item in result.sync.items] == [
        ("mismatched_common_keys", "rules: doc-1: port（str）")
    ]


def test_check_project_when_violations(
    tmp_path: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """違反があれば違反だけを返す（正常系）。"""
    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(tmp_path), config=BROKEN_CONFIG.format(name="broken"))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert len(result.violations) >= 1
    assert result.sync is None
    assert result.missing_paths == []
    assert result.script_errors == []


def test_check_project_when_script_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """動かないスクリプトを script_errors に入れる（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": SCRIPT_MISSING_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.script for item in result.script_errors] == ["python3 scripts/missing.py"]
    assert result.sync is None


DIRECT_COMMIT_CONFIG = (
    "name: direct\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/note/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [note, meme]\n"
)


def test_check_project_when_direct_commit(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """直コミットの設定の違反と警告（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": DIRECT_COMMIT_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/note/n1.yaml": "id: n1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.path for item in result.violations] == ["direct_commit.kinds[1]"]
    assert "direct_commit.branch" in [item.path for item in result.warnings]


DIRECT_COMMIT_OBJECT_CONFIG = (
    "name: direct\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/note/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "  - id: files\n"
    "    paths: [docs/files/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "direct_commit:\n"
    "  branch: develop\n"
)


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        pytest.param(
            '  kinds: [note, {id: files, body: "false"}]\n',
            ("direct_commit.kinds[1].body", "boolean"),
            id="body_not_boolean",
        ),
        pytest.param(
            "  kinds: [note, {id: memo, body: false}]\n",
            ("direct_commit.kinds[1]", "memo"),
            id="id_not_in_documents",
        ),
    ],
)
def test_check_project_when_direct_commit_object_kinds(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    kinds: str,
    expected: tuple[str, str],
) -> None:
    """直コミットの設定のオブジェクトの要素の違反（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": DIRECT_COMMIT_OBJECT_CONFIG + kinds,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/note/n1.yaml": "id: n1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.path for item in result.violations] == [expected[0]]
    assert expected[1] in result.violations[0].rule


def test_check_project_when_missing_paths(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """当たるファイルが無い範囲を返す（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {"project-index.yaml": EMPTY_NOTES_CONFIG, "schemas/rule.schema.yaml": RULE_SCHEMA},
    )
    (tmp_path / "notes").mkdir()
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.missing_paths == ["notes/*.yaml"]


def test_check_project_when_items_over_limit(
    make_source_dir: Callable[..., Path], make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """内訳を上限で切り、件数は全件を数える（正常系）。"""
    # 準備
    config = make_source_dir("alpha", unindexed=51)
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(config.parent)), handlers=handlers)
    # 検証
    assert result.sync is not None
    assert result.sync.unindexed_files == 51
    assert len(result.sync.items) == 50


def test_check_project_when_records_schema_mismatch(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """records の行のスキーマが 1 行のスキーマを持たなければ違反にする（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": FILES_ROW_CONFIG,
            "schemas/files.schema.yaml": (
                "title: file\n"
                "type: object\n"
                "required: [files]\n"
                "properties:\n"
                "  files:\n"
                "    type: array\n"
            ),
            "files.yaml": "files:\n  - path: a.md\n",
            "a.md": "# a\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [violation.path for violation in result.violations] == ["documents[0].schema"]
    assert "properties.files.items" in result.violations[0].rule
    assert result.sync is None


def test_check_project_when_records_schema(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """setup が作る組み合わせは違反にしない（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": FILES_ROW_CONFIG,
            "schemas/files.schema.yaml": FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"),
            "files.yaml": "files:\n  - path: a.md\n",
            "a.md": "# a\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.violations == []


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


def test_load_candidate(make_source_dir: Callable[..., Path]) -> None:
    """フォルダから設定を読む（正常系）。"""
    # 準備
    config = make_source_dir("alpha")
    # 実行
    candidate = _load_candidate(str(config.parent), config=None)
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
    candidate = _load_candidate(str(tmp_path), config=config_text)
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
    candidate = _load_candidate(str(legacy.parent), config=None)
    # 検証
    assert candidate.source is not None
    assert candidate.source.id == "alpha"
    # project-index.yaml を置くと、そちらを読む
    config.write_text(
        legacy.read_text(encoding="utf-8").replace("alpha", "beta", 1), encoding="utf-8"
    )
    renamed = _load_candidate(str(legacy.parent), config=None)
    assert renamed.source is not None
    assert renamed.source.id == "beta"


def test_load_candidate_when_not_found(tmp_path: Path) -> None:
    """設定が無い（異常系）。"""
    # 実行・検証
    with pytest.raises(ConfigNotFoundError):
        _load_candidate(str(tmp_path), config=None)


def test_load_candidate_when_parse_error(tmp_path: Path) -> None:
    """YAML として読めない（異常系）。"""
    # 実行・検証
    with pytest.raises(ConfigParseError):
        _load_candidate(str(tmp_path), config="name: [")


def test_source_states(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """状態ごとに持つ値を分ける（正常系）。"""
    # 準備
    old = make_source_dir("old", version="0")
    write_files(tmp_path / "broken", {"project-index.yaml": BROKEN_CONFIG.format(name="broken")})
    off = make_source_dir("off")
    handlers = admin_handlers(
        make_terminal_config,
        make_entry(str(old), source_id="old"),
        make_entry(str(tmp_path / "broken" / "project-index.yaml"), source_id="broken"),
        make_entry(str(off), source_id="off", enabled=False),
    )
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [state.id for state in states] == ["old", "broken", "off"]
    assert states[0].version_state == "old"
    assert states[0].sync is not None
    assert states[1].errors[0].startswith("documents[0].paths: ")
    assert states[1].version_state is None
    assert states[1].sync is None
    assert states[2].errors == []
    assert states[2].sync is None


@pytest.mark.parametrize(
    ("mine", "current", "expected"),
    [
        pytest.param("1", "1", "current", id="same"),
        pytest.param("1", "2", "old", id="older"),
        pytest.param("3", "2", "newer", id="newer"),
    ],
)
def test_version_state(mine: str, current: str, expected: str) -> None:
    """同じ・古い・新しいを分ける（正常系）。"""
    # 実行
    result = version_state(mine, current)
    # 検証
    assert result == expected


def test_version_state_when_not_integer() -> None:
    """整数でない（異常系）。"""
    # 実行・検証
    with pytest.raises(ValueError, match="invalid literal"):
        version_state("a", "1")


def test_check_project_when_alias_and_nav(
    make_alias_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """エイリアスのキーの違反と nav の警告（正常系）。"""
    # 準備
    config = make_alias_source_dir(broken=True, none_nav=True)
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(config.parent)), handlers=handlers)
    # 検証
    assert [(item.doc, item.path) for item in result.violations] == [
        ("docs/term/broken.yaml", "aliases")
    ]
    assert len(result.warnings) == 1
    assert result.warnings[0].path.startswith("nav.tabs[1].")
    assert result.warnings[0].rule.startswith("none:")
    assert result.alias_schema_version == "v0.3.0"


def test_source_states_when_not_checked(
    monkeypatch: pytest.MonkeyPatch,
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """検査が済んでいない配信元は同期の件数を持たず、ファイルをたどらない（正常系）。"""
    # 準備
    from project_index.features.admin import service as service_module

    alpha = make_source_dir("alpha", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(alpha), source_id="alpha")])
    handlers = build_handlers(terminal, load_settings())
    handlers.registry.reload(terminal)
    calls: list[str] = []

    def failing_check_sync(store: DocumentStore, source: ServedSource) -> SyncReport:
        calls.append(source.id)
        msg = "check_sync を呼んだ"
        raise AssertionError(msg)

    monkeypatch.setattr(service_module, "check_sync", failing_check_sync, raising=False)
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [(state.id, state.status) for state in states] == [("alpha", "serving")]
    assert states[0].sync is None
    assert calls == []


def test_source_states_without_refresh(
    monkeypatch: pytest.MonkeyPatch,
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """配信元ごとの `default_ref` の commit を確かめず、いま配信中の組を読む（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(alpha), source_id="alpha")])
    handlers = build_handlers(terminal, load_settings())
    handlers.registry.reload(terminal)
    [served] = handlers.registry.served()
    calls: list[str] = []

    def failing_get(source_id: str) -> ServedSource:
        calls.append(source_id)
        msg = "registry.get を呼んだ"
        raise AssertionError(msg)

    monkeypatch.setattr(handlers.registry, "get", failing_get)
    # 実行
    states = _source_states(handlers)
    # 検証
    assert [(state.id, state.status) for state in states] == [("alpha", "serving")]
    assert states[0].config_version == served.config.version
    assert calls == []


def test_source_states_without_sync(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """同期の件数を含めない指定では、検査の結果があっても `sync` を持たない（正常系）。"""
    # 準備
    alpha = make_source_dir("alpha", unindexed=1)
    handlers = admin_handlers(make_terminal_config, make_entry(str(alpha), source_id="alpha"))
    assert handlers.checks.get("alpha") is not None
    # 実行
    states = _source_states(handlers, with_sync=False)
    # 検証
    assert [(state.id, state.status, state.sync) for state in states] == [
        ("alpha", "serving", None)
    ]


def test_check_project_when_paths_base_invalid(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """paths_base と paths の範囲の違反（正常系）。"""
    # 準備
    write_files(
        tmp_path / "brain",
        {
            "project-index.yaml": (
                "name: brain\n"
                "paths_base: sub\n"
                "documents:\n"
                "  - id: notes\n"
                "    paths: [docs/a/*.yaml, docs/b/*.yaml, ../outside/*.yaml]\n"
                "    schema: note.schema.yaml\n"
            ),
            "note.schema.yaml": "title: note\ntype: object\n",
            "sub/.keep": "",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path / "brain")), handlers=handlers)
    # 検証
    assert sorted(violation.path for violation in result.violations) == [
        "documents[0].paths[2]",
        "paths_base",
    ]
    assert result.sync is None


def test_get_status_when_checking_and_exporting(
    make_handlers: Callable[..., Handlers],
) -> None:
    """裏の検査と書き出しの最中を返す（正常系）。"""
    # 準備
    handlers = make_handlers(
        registry=SourceRegistry(exclusion_check=search_exclude_violations),
        checks=SimpleNamespace(checking=True),
        snapshots=SimpleNamespace(exporting=True),
    )
    # 実行
    status = get_status(handlers)
    # 検証
    assert status.checking is True
    assert status.exporting is True
    assert status.loading is False


def test_check_project_when_disk_storage(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """disk を指定して commit していない設定を検査する（正常系）。"""
    # 準備
    root = git_repo({"README.md": "readme\n"})
    write_files(
        root,
        {
            "project-index.local.yaml": sample_files["project-index.yaml"],
            "schemas/rule.schema.yaml": sample_files["schemas/rule.schema.yaml"],
            "docs/rule/doc-1.yaml": sample_files["docs/rule/doc-1.yaml"],
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(root / "project-index.local.yaml"), storage_type="disk")
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.missing_refs == 0
    assert result.sync.unindexed_files == 0
    assert result.sync.missing_body_files == 0


SQLITE_CHECK_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "  - id: notes_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      limit: 1\n"
    "      columns: [{name: id, description: ID}, {name: title, description: タイトル}]\n"
    "  - id: no_table\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: memos\n"
    "      columns: [{name: id, description: ID}]\n"
    "  - id: no_column\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}, {name: heading, description: 見出し}]\n"
    "  - id: no_file\n"
    "    sqlite:\n"
    "      file: data/missing.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
)


def test_check_project_when_sqlite(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_notes_db: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """SQLite の行のファイル・表・列の欠けを違反にし、上限の超過を警告にする（異常系）。"""
    # 準備
    clone = git_repo(
        {
            "project-index.yaml": SQLITE_CHECK_CONFIG,
            "schemas/rule.schema.yaml": "title: rule\ntype: object\n",
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
            ".gitignore": "data/\n",
        }
    )
    worktree = tmp_path / "wt"
    run_git(clone, "worktree", "add", "-b", "feat", str(worktree))
    make_notes_db(clone)
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(worktree))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert [v.path for v in result.violations] == [
        "documents[2].sqlite.table",
        "documents[3].sqlite.columns[1].name",
        "documents[4].sqlite.file",
    ]
    assert [w.path for w in result.warnings] == ["documents[1].sqlite.limit"]
    assert "1" in result.warnings[0].rule
