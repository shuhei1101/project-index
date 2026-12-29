from __future__ import annotations

import dataclasses
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.describe.service import describe
from project_index.features.describe.source_checks import SourceChecks
from project_index.features.describe.types import (
    CollectedWarnings,
    DescribeRequest,
    KindSchemaResult,
    OutsideSource,
    SourceGuideResult,
    SourceListResult,
)
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.settings.types import SourceEntry, TerminalConfig
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ServedSource,
    SourceConfig,
)
from project_index.main import build_handlers
from project_index.shared.errors import UnknownKindError, ValidationFailedError
from project_index.shared.narrowing import as_yaml_object
from project_index.shared.settings import load_settings
from tests.conftest import dig

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Sequence

    from project_index.features.sources.registry import SourceRegistry
    from project_index.server.deps import Handlers

SCHEMA_TEXT = "description: 規約の文書\ntype: object\n"
# 偽の配信元では警告を求めないので、端末の設定はどの値でもよい
TERMINAL = TerminalConfig(
    file=Path("/w/settings.yaml"),
    version="1",
    clone=Path("/w/clone"),
    state_dir=Path("/w/state"),
    log_dir=Path("/w/state/logs"),
    listen_port=8786,
    log_level="INFO",
)


@pytest.fixture(autouse=True)
def no_warnings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """偽の配信元で警告を求めないよう、本物の配信元を使うテスト以外では警告の収集を空にする。"""
    # 本物の配信元を使用するテスト以外か（keywords はテスト関数の名前を持つ）
    real = {
        "test_describe_when_warned",
        "test_describe_when_sqlite_kind",
        "test_describe_when_warnings_full",
        "test_describe_when_warnings_omitted",
    }
    if not real & set(request.keywords):
        monkeypatch.setattr(
            "project_index.features.describe.service.collect_warnings", _no_warnings
        )


@pytest.fixture
def store(tmp_path: Path) -> DocumentStore:
    """リビジョンの書き出しを `tmp_path` に置く文書のストアを返す。"""
    return DocumentStore(SnapshotStore(tmp_path / "snapshots"))


@pytest.fixture
def folder_source(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """スキーマのファイルと説明書を持つ Git 管理外の配信元 sample を返す。"""
    root = tmp_path / "sample"
    write_files(root, {"schemas/rule.schema.yaml": SCHEMA_TEXT})
    table = DocumentTable(
        id="rules",
        paths=["docs/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"name": "title"},
    )
    config = make_source_config(documents=[table], instructions="着手前に規約を引く")
    return make_served_source(
        id="sample",
        root=root,
        config=config,
        schemas={"rules": {"description": "規約の文書", "type": "object"}},
    )


def _describe(
    source_registry: SourceRegistry, store: DocumentStore, cwd: Path, **request: object
) -> SourceListResult | SourceGuideResult | KindSchemaResult:
    """作業場所 `cwd` から `describe` を呼ぶ。"""
    return describe(
        DescribeRequest.model_validate({"cwd": str(cwd), **request}),
        registry=source_registry,
        store=store,
        terminal=TERMINAL,
        checks=SourceChecks(),
    )


def test_describe(
    store: DocumentStore,
    folder_source: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """使える配信元の一覧（正常系）。"""
    # 準備
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=[str(folder_source.root)], scope_write=[]
    )
    other = make_served_source(
        id="other", root=Path("/w/other"), scope_read=["/zzz"], scope_write=[]
    )
    registry = make_registry(folder_source, notes, other)
    # 実行
    result = _describe(registry, store, folder_source.root)
    # 検証
    assert isinstance(result, SourceListResult)
    assert result.workplace.source_id == "sample"
    assert [(item.source_id, item.access, item.current) for item in result.sources] == [
        ("sample", "write", True),
        ("notes", "read", False),
    ]
    assert result.outside_sources is None
    assert result.warnings == []
    assert result.warnings_note is None
    assert result.warnings_omitted_sources is None


def test_describe_when_source_when_listed(
    store: DocumentStore,
    folder_source: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """一覧と説明書に使う場面を入れる（正常系）。"""
    # 準備
    sample = dataclasses.replace(
        folder_source,
        config=folder_source.config.model_copy(
            update={"when": ["規約を確かめるとき", "設計書を書く前"]}
        ),
    )
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=[str(sample.root)], scope_write=[]
    )
    registry = make_registry(sample, notes)
    # 実行
    listed = _describe(registry, store, sample.root)
    guide = _describe(registry, store, sample.root, source="sample")
    # 検証
    assert isinstance(listed, SourceListResult)
    assert [(item.source_id, item.when) for item in listed.sources] == [
        ("sample", ["規約を確かめるとき", "設計書を書く前"]),
        ("notes", []),
    ]
    assert isinstance(guide, SourceGuideResult)
    assert guide.when == ["規約を確かめるとき", "設計書を書く前"]


def test_describe_when_refresh_requested(
    store: DocumentStore,
    folder_source: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., SourceRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """引数なしの一覧は裏の確認を依頼して待たずに返す（正常系）。"""
    # 準備
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=[str(folder_source.root)], scope_write=[]
    )
    other = make_served_source(
        id="other",
        root=Path("/w/other"),
        scope_read=["/zzz"],
        scope_write=[],
        outside_read=True,
        config=make_source_config(when=["別の配信元を引くとき"]),
    )
    registry = make_registry(folder_source, notes, other)
    requested: list[list[str]] = []

    def fake_refresh_later(source_ids: Sequence[str]) -> list[threading.Thread]:
        requested.append(list(source_ids))
        return []

    monkeypatch.setattr(registry, "refresh_later", fake_refresh_later)
    # 実行
    result = _describe(registry, store, folder_source.root, outside_scope=True)
    # 検証
    assert requested == [["sample", "notes", "other"]]
    assert isinstance(result, SourceListResult)
    assert result.outside_sources == [
        OutsideSource(id="other", description="", when=["別の配信元を引くとき"])
    ]


def test_describe_when_warned(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """既定の `summary` で作業中の配信元の警告を 1 行にまとめて添える（正常系）。"""
    # 準備
    config = make_source_dir("sample", unindexed=1)
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="sample")])
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    # 実行
    result = describe(
        DescribeRequest(cwd=str(config.parent)),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    # 検証
    assert isinstance(result, SourceListResult)
    assert result.warnings == ["sample: 管理用の YAML に無いファイル 1"]
    assert result.warnings_note == (
        "1 件ごとの詳細は warnings: full、件数の内訳は check_project で確認できます"
    )
    assert result.warnings_omitted_sources is None


def test_describe_when_outside_list(
    store: DocumentStore,
    folder_source: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """作業範囲の外で参照できる配信元の一覧（正常系）。"""
    # 準備
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=[str(folder_source.root)], scope_write=[]
    )
    other = make_served_source(
        id="other",
        root=Path("/w/other"),
        scope_read=["/zzz"],
        scope_write=[],
        outside_read=True,
        config=make_source_config(description="別の配信元"),
    )
    closed = make_served_source(
        id="closed", root=Path("/w/closed"), scope_read=["/yyy"], scope_write=[], outside_read=False
    )
    registry = make_registry(folder_source, notes, other, closed)
    # 実行
    result = _describe(registry, store, folder_source.root, outside_scope=True)
    # 検証
    assert isinstance(result, SourceListResult)
    assert [item.source_id for item in result.sources] == ["sample", "notes"]
    assert result.outside_sources == [OutsideSource(id="other", description="別の配信元")]


def test_describe_when_outside_list_empty(
    store: DocumentStore,
    folder_source: ServedSource,
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """作業範囲の外で参照できる配信元が無い（正常系）。"""
    # 準備
    notes = make_served_source(
        id="notes", root=Path("/w/notes"), scope_read=[str(folder_source.root)], scope_write=[]
    )
    registry = make_registry(folder_source, notes)
    # 実行
    result = _describe(registry, store, folder_source.root, outside_scope=True)
    # 検証
    assert isinstance(result, SourceListResult)
    assert result.outside_sources == []


def test_describe_when_source(
    store: DocumentStore, folder_source: ServedSource, make_registry: Callable[..., SourceRegistry]
) -> None:
    """説明書と種類（正常系）。"""
    # 実行
    result = _describe(make_registry(folder_source), store, folder_source.root, source="sample")
    # 検証
    assert isinstance(result, SourceGuideResult)
    assert result.instructions == "着手前に規約を引く"
    assert [(kind.id, kind.description) for kind in result.kinds] == [("rules", "規約の文書")]


def test_describe_when_metadata_only_kinds(
    tmp_path: Path,
    store: DocumentStore,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """本文の直コミットを断る種類を返す（正常系）。"""
    # 準備
    root = tmp_path / "sample"
    write_files(root, {"schemas/rule.schema.yaml": SCHEMA_TEXT})
    tables = [
        DocumentTable(id=kind, paths=[f"{kind}/*.yaml"], schema_path="schemas/rule.schema.yaml")
        for kind in ("note", "files")
    ]
    config = make_source_config(
        documents=tables,
        direct_commit=DirectCommitConfig(
            branch="develop", kinds=["note", "files"], metadata_only_kinds=["files"]
        ),
    )
    source = make_served_source(
        id="sample",
        root=root,
        config=config,
        schemas={"note": {"type": "object"}, "files": {"type": "object"}},
        direct_commit_scope=[str(root)],
    )
    # 実行
    result = _describe(make_registry(source), store, root, source="sample")
    # 検証
    assert isinstance(result, SourceGuideResult)
    assert result.direct_commit is not None
    assert result.direct_commit.kinds == ["note", "files"]
    assert result.direct_commit.metadata_only_kinds == ["files"]


def test_describe_when_kind(
    store: DocumentStore, folder_source: ServedSource, make_registry: Callable[..., SourceRegistry]
) -> None:
    """種類のスキーマ（正常系）。"""
    # 実行
    result = _describe(
        make_registry(folder_source), store, folder_source.root, source="sample", kind="rules"
    )
    # 検証
    assert isinstance(result, KindSchemaResult)
    assert result.schema_text == SCHEMA_TEXT
    assert result.metadata == {"name": "title"}


def test_describe_when_unknown_kind(
    store: DocumentStore, folder_source: ServedSource, make_registry: Callable[..., SourceRegistry]
) -> None:
    """知らない種類（異常系）。"""
    # 実行・検証
    with pytest.raises(UnknownKindError) as exc_info:
        _describe(
            make_registry(folder_source),
            store,
            folder_source.root,
            source="sample",
            kind="no-such-kind",
        )
    assert exc_info.value.kinds == ["rules"]


@pytest.fixture
def worktree_source(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    sample_files: dict[str, str],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
) -> tuple[ServedSource, Path]:
    """git リポジトリの配信元 sample と、そのワークツリー x を返す。"""
    clone = git_repo(sample_files)
    worktree = clone / ".claude" / "worktrees" / "x"
    run_git(clone, "worktree", "add", "-b", "feat/x", str(worktree))
    source = make_served_source(
        id="sample",
        root=clone,
        config=make_source_config(),
        config_files=[clone / "project-index.yaml"],
        is_git=True,
        repo_root=clone,
        scope_write=[str(clone)],
        worktree_globs=[str(clone / ".claude" / "worktrees" / "*")],
    )
    return source, worktree


def test_describe_when_worktree(
    store: DocumentStore,
    worktree_source: tuple[ServedSource, Path],
    sample_files: dict[str, str],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """ワークツリーの設定で説明する（正常系）。"""
    # 準備
    source, worktree = worktree_source
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + "instructions: ワークツリーの値\n", encoding="utf-8"
    )
    # 実行
    result = _describe(make_registry(source), store, worktree, source="sample")
    # 検証
    assert isinstance(result, SourceGuideResult)
    assert result.instructions == "ワークツリーの値"


def test_describe_when_worktree_config_invalid(
    store: DocumentStore,
    worktree_source: tuple[ServedSource, Path],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """ワークツリーの設定が検証に通らない（異常系）。"""
    # 準備
    source, worktree = worktree_source
    (worktree / "project-index.yaml").write_text(
        "name: sample\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n",
        encoding="utf-8",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        _describe(make_registry(source), store, worktree, source="sample")
    assert [v.path for v in exc_info.value.violations] == ["documents[0].paths"]


def test_describe_when_refs_and_worktrees(
    store: DocumentStore,
    worktree_source: tuple[ServedSource, Path],
    run_git: Callable[..., str],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """ブランチとワークツリー（正常系）。"""
    # 準備
    source, _ = worktree_source
    run_git(source.root, "tag", "-a", "v0.1.0", "-m", "release")
    # 実行
    result = _describe(make_registry(source), store, source.root, source="sample")
    # 検証
    assert isinstance(result, SourceGuideResult)
    assert result.refs is not None
    assert {"develop", "feat/x"} <= set(result.refs["branches"])
    assert result.refs["tags"] == ["v0.1.0"]
    assert result.worktrees is not None
    assert result.worktrees[0].branch == "feat/x"


def _no_warnings(*args: object, **kwargs: object) -> CollectedWarnings:
    """警告を集めない偽物。"""
    return CollectedWarnings()


def _wait_checked(handlers: Handlers) -> None:
    """裏の検査とリビジョンの書き出しが済むまで待つ（30 秒を超えたら AssertionError）。"""
    deadline = time.monotonic() + 30
    while handlers.checks.checking or handlers.snapshots.exporting:
        assert time.monotonic() < deadline, "待ち時間の上限を超えた"
        time.sleep(0.05)


def test_describe_when_sqlite_kind(
    make_sqlite_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """SQLite の行の種類はスキーマの代わりに列の説明を返し、開けない行と上限の超過を警告する（正常系）。"""
    # 準備
    config = make_sqlite_source_dir()
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="sample")])
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    cwd = str(config.parent)
    # 実行
    kind = describe(
        DescribeRequest(cwd=cwd, source="sample", kind="notes_db"),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    listed = describe(
        DescribeRequest(cwd=cwd, warnings="full"),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    guide = describe(
        DescribeRequest(cwd=cwd, source="sample"),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    # 検証
    assert isinstance(guide, SourceGuideResult)
    assert [(k.id, k.sqlite) for k in guide.kinds] == [
        ("rules", False),
        ("notes_db", True),
        ("missing_db", True),
    ]
    assert isinstance(kind, KindSchemaResult)
    assert kind.columns is not None
    assert [(c.name, c.type) for c in kind.columns] == [
        ("id", "text"),
        ("title", "text"),
        ("summary", "text"),
        ("tags", "json"),
        ("aliases", "json"),
    ]
    assert kind.schema_text == ""
    assert list(as_yaml_object(dig(kind.schema, "properties"))) == [
        "id",
        "title",
        "summary",
        "tags",
        "aliases",
    ]
    assert isinstance(listed, SourceListResult)
    assert len(listed.warnings) == 2
    assert listed.warnings[0].startswith("sample: notes_db: ")
    assert "1" in listed.warnings[0]
    assert listed.warnings[1].startswith("sample: missing_db: ")
    assert "data/missing.db" in listed.warnings[1]


MISSING_FILES_CONFIG = (
    "name: notes\n"
    "documents:\n"
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def _notes_with_missing_file(
    root: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> Path:
    """ファイルが無い行を 1 件持つ配信元 notes を作り、`project-index.yaml` のパスを返す。"""
    write_files(
        root,
        {
            "project-index.yaml": MISSING_FILES_CONFIG,
            "schemas/files.schema.yaml": "title: file\ntype: object\n",
            "src/files.yaml": "files:\n  - path: x.py\n",
        },
    )
    return root / "project-index.yaml"


def test_describe_when_warnings_full(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """`warnings: full` で使える配信元の全ての警告を 1 件 1 行で添える（正常系）。"""
    # 準備
    config = make_source_dir("sample", unindexed=1)
    notes = _notes_with_missing_file(tmp_path / "notes", write_files)
    terminal = make_terminal_config(
        sources=[
            make_entry(str(config), source_id="sample"),
            make_entry(str(notes), source_id="notes", scope={"read": [str(config.parent)]}),
        ]
    )
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    # 実行
    result = describe(
        DescribeRequest(cwd=str(config.parent), warnings="full"),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    # 検証
    assert isinstance(result, SourceListResult)
    assert len(result.warnings) == 2
    assert result.warnings[0].startswith("sample: 管理用の YAML に無いファイルが 1 件あります")
    assert result.warnings[1].startswith("notes: ファイルが無い行が 1 件あります")
    assert result.warnings_note is None
    assert result.warnings_omitted_sources is None


def test_describe_when_warnings_omitted(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """既定の `summary` で作業中でない配信元の警告を省き、省いた数を返す（正常系）。"""
    # 準備
    config = make_source_dir("sample")
    notes = _notes_with_missing_file(tmp_path / "notes", write_files)
    terminal = make_terminal_config(
        sources=[
            make_entry(str(config), source_id="sample"),
            make_entry(str(notes), source_id="notes", scope={"read": [str(config.parent)]}),
        ]
    )
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    # 実行
    result = describe(
        DescribeRequest(cwd=str(config.parent)),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    # 検証
    assert isinstance(result, SourceListResult)
    assert result.warnings == []
    assert result.warnings_note is not None
    assert result.warnings_note.startswith("ほかの配信元 1 件の注意を省きました。")
    assert result.warnings_omitted_sources == 1


JSON_COLUMNS_CONFIG = """\
name: sample
documents:
  - id: notes_db
    sqlite:
      file: data/notes.db
      table: notes
      columns:
        - {name: id, description: ID}
        - {name: title, description: タイトル}
        - name: stats
          type: json
          description: 統計
          json:
            schema:
              type: object
              properties:
                count: {type: integer}
                projects: {type: array, items: {type: string}}
        - name: actions
          type: json
          description: 操作
          json:
            schema:
              type: array
              items:
                type: object
                properties:
                  issue:
                    type: object
                    properties:
                      number: {type: integer}
        - {name: labels, type: json, description: ラベル}
"""


def test_describe_when_json_column_schema(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """構造を宣言した JSON 列の宣言と列内のキーを返す（正常系）。"""
    from project_index.features.describe.types import JsonField

    # 準備
    root = tmp_path / "sample"
    write_files(root, {"project-index.yaml": JSON_COLUMNS_CONFIG})
    config = root / "project-index.yaml"
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="sample")])
    handlers = build_handlers(terminal, load_settings())
    handlers.reload_sources(terminal)
    _wait_checked(handlers)
    # 実行
    result = describe(
        DescribeRequest(cwd=str(root), source="sample", kind="notes_db"),
        registry=handlers.registry,
        store=handlers.store,
        terminal=handlers.terminal,
        checks=handlers.checks,
    )
    # 検証
    assert isinstance(result, KindSchemaResult)
    assert result.columns is not None
    guides = {column.name: column.json for column in result.columns}
    assert guides["stats"] is not None
    assert guides["stats"].schema == {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "projects": {"type": "array", "items": {"type": "string"}},
        },
    }
    assert guides["stats"].fields == [
        JsonField(name="stats.count", type="number"),
        JsonField(name="stats.projects", type="array"),
    ]
    assert guides["actions"] is not None
    assert guides["actions"].fields == [
        JsonField(name="actions[].issue", type="object"),
        JsonField(name="actions[].issue.number", type="number"),
    ]
    assert guides["labels"] is None
    assert guides["title"] is None
