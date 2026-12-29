from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents import dates_cache as dates_cache_module
from project_index.features.documents import file_cache as file_cache_module
from project_index.features.documents import indexable as indexable_module
from project_index.features.documents import loader as loader_module
from project_index.features.documents import parse_reader as parse_reader_module
from project_index.features.documents import revision_cache as revision_cache_module
from project_index.features.documents import revision_loads as revision_loads_module
from project_index.features.documents import schema as schema_module
from project_index.features.documents import schema_cache as schema_cache_module
from project_index.features.documents import store as store_module
from project_index.features.documents import worktree_walks as worktree_walks_module
from project_index.features.documents.file_contents import WorktreeContents
from project_index.features.documents.parse_reader import ParseReader
from project_index.features.documents.store import DocumentStore
from project_index.features.history import query as query_module
from project_index.features.history import snapshot as snapshot_module
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.sources.schema_ref import SchemaRef
from project_index.features.sources.types import DocumentTable, ServedSource, SourceConfig
from project_index.integrations import git as git_module
from project_index.shared.background import BackgroundGate
from project_index.shared.errors import DocumentNotFoundError, UnknownKindError
from project_index.shared.narrowing import as_yaml_object
from project_index.shared.runtime import ExecutionSlots
from tests.conftest import dig, load_yaml
from tests.unit.project_index.conftest import notes_db_table

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from project_index.features.access.types import Target
    from project_index.features.documents.parse_store import ParseStore
    from project_index.features.documents.parsed import ParsedFileKey
    from project_index.features.documents.revision_loads import RevisionLoad
    from project_index.features.documents.types import Document, LoadResult
    from project_index.shared.json_types import YamlObject


OCT_01 = "2026-10-01T12:00:00+09:00"


FILES_SCHEMA_TEMPLATE = Path(__file__).parents[5] / "templates" / "files.schema.yaml"


OCT_02 = "2026-10-02T12:00:00+09:00"


OCT_03 = "2026-10-03T12:00:00+09:00"


RULES_TABLE = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
)


@pytest.fixture
def git_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """文書のストア・リビジョンの解決・書き出しが起動する git の引数を記録し、その並びを返す。"""
    calls: list[list[str]] = []
    original = git_module.run_git

    def _run(args: list[str], *rest: object, **kwargs: object) -> str | bytes:
        calls.append(list(args))
        return original(args, *rest, **kwargs)

    for module in (revision_cache_module, dates_cache_module, query_module, snapshot_module):
        monkeypatch.setattr(module, "run_git", _run)
    return calls


def _git_source(
    root: Path,
    repo_root: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    *,
    source_id: str = "sample",
) -> ServedSource:
    """行 `rules` を持ち、`default_ref` が `develop` の Git の配信元を返す。"""
    return make_served_source(
        id=source_id,
        root=root,
        is_git=True,
        repo_root=repo_root,
        config=make_source_config(documents=[RULES_TABLE], default_ref="develop"),
    )


@pytest.fixture
def document_store(tmp_path: Path) -> DocumentStore:
    """リビジョンの書き出しを `tmp_path` に置く文書のストアを返す。"""
    return DocumentStore(SnapshotStore(tmp_path / "snapshots"))


@pytest.fixture
def walk_calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """本物の `walk_files` を包んで呼ばれた `root` を記録し、その並びを返す。"""
    calls: list[Path] = []
    original = indexable_module.walk_files

    def _walk(root: Path, **kwargs: object) -> object:
        calls.append(root)
        return cast("Callable[..., object]", original)(root, **kwargs)

    for module in (indexable_module, loader_module, store_module):
        monkeypatch.setattr(module, "walk_files", _walk, raising=False)
    return calls


@pytest.fixture
def workspace(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Target:
    """rules（YAML 2 件）と notes（管理用の YAML で配信する Markdown 2 件）を持つ Git の管理外の配信元の読む場所を返す。"""
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "rules/b.yaml": "id: b\nname: B\n",
            "notes/files.yaml": "files:\n  - path: x.md\n  - path: y.md\n",
            "notes/x.md": "# X\n",
            "notes/y.md": "# Y\n",
        },
    )
    documents = [
        DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"),
        DocumentTable(
            id="notes",
            paths=["notes/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    return make_target(source)


def test_document_store_load(document_store: DocumentStore, workspace: Target) -> None:
    """行ごとに集める（正常系）。"""
    # 実行
    result = document_store.load(workspace)
    # 検証
    assert [(doc.kind, doc.id) for doc in result.documents] == [
        ("rules", "a"),
        ("rules", "b"),
        ("notes", "notes/x.md"),
        ("notes", "notes/y.md"),
    ]
    assert result.problems == []


def test_document_store_load_when_cached(
    document_store: DocumentStore,
    workspace: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """変わったファイルだけ再読み込みする（正常系）。"""
    # 準備
    calls = _recording_parse_text(monkeypatch)
    document_store.load(workspace)
    calls.clear()
    write_files(workspace.base, {"rules/a.yaml": "id: a\nname: A2 changed\n"})
    # 実行
    result = document_store.load(workspace)
    # 検証
    assert calls == ["rules/a.yaml"]
    assert result.documents[0].data["name"] == "A2 changed"


def test_document_store_load_when_table_changed(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """行の定義が変わると再読み込みする（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\nname: A\nrefs:\n  - to: b\n    type: references\n",
            "rules/b.yaml": "id: b\nname: B\n",
        },
    )
    before = DocumentTable(
        id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    after = DocumentTable(
        id="rules",
        paths=["rules/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"related": "refs"},
    )
    before_target = make_target(
        make_served_source(root=root, config=make_source_config(documents=[before]))
    )
    after_target = make_target(
        make_served_source(root=root, config=make_source_config(documents=[after]))
    )
    calls = _recording_parse_text(monkeypatch)
    document_store.load(before_target)
    calls.clear()
    # 実行
    result = document_store.load(after_target)
    # 検証
    assert "rules/a.yaml" in calls
    assert result.documents[0].id == "a"
    assert result.documents[0].metadata["related"] == [{"to": "b", "type": "references"}]
    a_keys = [
        key for key in document_store.caches.files._files if key[0] == root / "rules" / "a.yaml"
    ]
    assert len(a_keys) == 1


def test_document_store_load_when_deleted(document_store: DocumentStore, workspace: Target) -> None:
    """削除されたファイル（正常系）。"""
    # 準備
    document_store.load(workspace)
    (workspace.base / "rules" / "b.yaml").unlink()
    # 実行
    result = document_store.load(workspace)
    # 検証
    assert [doc.path for doc in result.documents if doc.kind == "rules"] == ["rules/a.yaml"]


def test_document_store_load_when_duplicate_id(
    document_store: DocumentStore,
    workspace: Target,
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """重なった ID（正常系）。"""
    # 準備
    write_files(
        workspace.base, {"rules/a.yaml": "id: x\nname: A\n", "rules/b.yaml": "id: x\nname: B\n"}
    )
    # 実行
    result = document_store.load(workspace, kinds=["rules"])
    # 検証
    assert [doc.path for doc in result.documents] == ["rules/a.yaml"]
    assert [(p.path, p.reason) for p in result.problems] == [("rules/b.yaml", "duplicate_id")]
    assert [doc.path for doc in result.duplicates] == ["rules/b.yaml"]


def test_document_store_load_when_ref(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """過去のリビジョン（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\nname: old\n"}, date=OCT_01)
    first = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"rules/a.yaml": "id: a\nname: new\n"})
    documents = [
        DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml")
    ]
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=documents, default_ref="develop"),
    )
    target = make_target(source, ref=first)
    # 実行
    result = document_store.load(target)
    # 検証
    assert result.documents[0].data["name"] == "old"
    assert result.documents[0].updated == datetime.fromisoformat(OCT_01)


def test_document_store_load_when_commit(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解いた commit を持つ読む場所は解き直さない（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\nname: old\n"}, date=OCT_01)
    first = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"rules/a.yaml": "id: a\nname: new\n"})
    run_git(root, "commit", "-am", "new")
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=first)
    calls: list[str] = []
    original = query_module.resolve_ref

    def recording(repo_root: Path, ref: str, **kwargs: object) -> object:
        calls.append(ref)
        return cast("Callable[..., object]", original)(repo_root, ref, **kwargs)

    monkeypatch.setattr(store_module, "resolve_ref", recording)
    # 実行
    result = document_store.load(target)
    # 検証
    assert result.documents[0].data["name"] == "old"
    assert calls == []


def _recording_parse_text(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """本物の『内容の解析』を包んで呼ばれたパスを記録し、その並びを返す。"""
    calls: list[str] = []
    real = parse_reader_module.parse_text

    def recording(text: str, key: ParsedFileKey, *args: object, **kwargs: object) -> object:
        calls.append(key.path)
        return cast("Callable[..., object]", real)(text, key, *args, **kwargs)

    monkeypatch.setattr(parse_reader_module, "parse_text", recording)
    return calls


def _two_commits(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
) -> tuple[Path, str, str]:
    """`rules/a.yaml`・`rules/b.yaml` の commit と、`rules/a.yaml` だけを書き換えた commit を作る。"""
    root = git_repo({"rules/a.yaml": "id: a\nname: A\n", "rules/b.yaml": "id: b\nname: B\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"rules/a.yaml": "id: a\nname: A2\n"})
    run_git(
        root, "commit", "-am", "a2", env={"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    )
    second = run_git(root, "rev-parse", "HEAD").strip()
    return root, first, second


def test_document_store_load_when_revision_reused(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新しい commit でも変わったファイルだけ再読み込みする（正常系）。"""
    # 準備
    root, first, second = _two_commits(git_repo, write_files, run_git)
    source = _git_source(root, root, make_source_config, make_served_source)
    calls = _recording_parse_text(monkeypatch)
    document_store.load(make_target(source, ref="develop", commit=first))
    calls.clear()
    # 実行
    result = document_store.load(make_target(source, ref="develop", commit=second))
    # 検証
    assert calls == ["rules/a.yaml"]
    by_id = {document.id: document for document in result.documents}
    assert by_id["a"].data["name"] == "A2"
    assert by_id["a"].updated == datetime.fromisoformat(OCT_02)
    assert by_id["b"].data["name"] == "B"


def test_document_store_load_when_revision_reused_after_clear(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配信元の組み立て直しの後も変わったファイルだけ再読み込みする（正常系）。"""
    # 準備
    root, first, second = _two_commits(git_repo, write_files, run_git)
    source = _git_source(root, root, make_source_config, make_served_source)
    calls = _recording_parse_text(monkeypatch)
    document_store.load(make_target(source, ref="develop", commit=first))
    document_store.clear()
    calls.clear()
    # 実行
    document_store.load(make_target(source, ref="develop", commit=second))
    # 検証
    assert calls == ["rules/a.yaml"]


def test_document_store_load_when_revision_table_changed(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文書の行の定義が変われば再読み込みする（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\ntitle: T\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()

    def source_with(metadata: dict[str, str]) -> ServedSource:
        table = DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            metadata=metadata,
        )
        return make_served_source(
            root=root,
            is_git=True,
            repo_root=root,
            config=make_source_config(documents=[table], default_ref="develop"),
        )

    calls = _recording_parse_text(monkeypatch)
    document_store.load(make_target(source_with({}), ref="develop", commit=head))
    # 実行
    result = document_store.load(
        make_target(source_with({"name": "title"}), ref="develop", commit=head)
    )
    # 検証
    assert calls == ["rules/a.yaml", "rules/a.yaml"]
    assert result.documents[0].metadata["name"] == "T"


def test_document_store_load_when_dates_shared_repo(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """同じリポジトリで root の違う配信元の日時を取り違えない（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-b", "develop")
    write_files(repo, {"docs/rules/a.yaml": "id: a\n"})
    run_git(repo, "add", "-A")
    run_git(
        repo, "commit", "-m", "docs", env={"GIT_AUTHOR_DATE": OCT_01, "GIT_COMMITTER_DATE": OCT_01}
    )
    write_files(repo, {"dev/rules/a.yaml": "id: a\n"})
    run_git(repo, "add", "-A")
    run_git(
        repo, "commit", "-m", "dev", env={"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    )
    head = run_git(repo, "rev-parse", "HEAD").strip()
    docs = _git_source(
        repo / "docs", repo, make_source_config, make_served_source, source_id="docs"
    )
    dev = _git_source(repo / "dev", repo, make_source_config, make_served_source, source_id="dev")
    # 実行
    from_docs = document_store.load(make_target(docs, ref="develop", commit=head))
    from_dev = document_store.load(make_target(dev, ref="develop", commit=head))
    # 検証
    assert from_docs.documents[0].updated == datetime.fromisoformat(OCT_01)
    assert from_dev.documents[0].updated == datetime.fromisoformat(OCT_02)


def test_document_store_load_when_unknown_kind(
    document_store: DocumentStore, workspace: Target
) -> None:
    """無い種類（異常系）。"""
    # 実行・検証
    with pytest.raises(UnknownKindError):
        document_store.load(workspace, kinds=["x"])


def test_document_store_load_when_many_tables(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    walk_calls: list[Path],
) -> None:
    """行がいくつあってもフォルダを 1 回だけたどる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "notes/files.yaml": "files:\n  - path: x.md\n",
            "notes/x.md": "# X\n",
            "src/files.yaml": "files:\n  - path: a.py\n",
            "src/a.py": "a = 1\n",
        },
    )
    documents = [
        DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"),
        DocumentTable(
            id="notes",
            paths=["notes/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
        DocumentTable(
            id="src",
            paths=["src/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    result = document_store.load(make_target(source))
    # 検証
    assert len(walk_calls) == 1
    assert [(doc.kind, doc.id) for doc in result.documents] == [
        ("rules", "a"),
        ("notes", "notes/x.md"),
        ("src", "src/a.py"),
    ]


def test_document_store_blob_reader(
    git_repo: Callable[..., Path],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """同じリポジトリには同じ読み取りを返却する（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\nname: A\n"})
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop")
    # 実行
    first = document_store.blob_reader(target)
    second = document_store.blob_reader(target)
    # 検証
    assert first is second
    assert first.repo_root == root


def test_document_store_get(document_store: DocumentStore, workspace: Target) -> None:
    """渡した順（正常系）。"""
    # 実行
    result = document_store.get(workspace, ["b", "a"])
    # 検証
    assert [doc.id for doc in result] == ["b", "a"]


def test_document_store_get_when_missing(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """無い ID と近い候補（異常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"rules/auth.yaml": "id: rule-auth\nname: Auth\n"})
    documents = [
        DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml")
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    target = make_target(source)
    # 実行・検証
    with pytest.raises(DocumentNotFoundError) as exc_info:
        document_store.get(target, ["rule-auht", "zzz"])
    assert exc_info.value.missing == ["rule-auht", "zzz"]
    assert exc_info.value.candidates["rule-auht"] == ["rule-auth"]
    assert exc_info.value.candidates["zzz"] == []


def test_document_store_schema_when_worktree(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """ワークツリーのスキーマ（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    worktree = tmp_path / "wt"
    write_files(clone, {"schemas/rule.schema.yaml": "type: object\nrequired: [id, name]\n"})
    write_files(worktree, {"schemas/rule.schema.yaml": "type: object\nrequired: [id]\n"})
    documents = [
        DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
        )
    ]
    startup = {"type": "object", "required": ["id", "name"]}
    source = make_served_source(
        root=clone,
        config=make_source_config(documents=documents),
        schemas={"rules": startup},
    )
    in_worktree = make_target(source, base=worktree, worktree=worktree)
    in_clone = make_target(source)
    # 実行
    from_worktree = document_store.schema(in_worktree, "rules")
    from_clone = document_store.schema(in_clone, "rules")
    # 検証
    assert from_worktree["required"] == ["id"]
    assert from_clone == startup


def test_document_store_schema_when_schema_ref_differs(
    document_store: DocumentStore,
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """同じ配信元の ID でも行の定義が違う起動時のスキーマを取り違えない（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    worktree = tmp_path / "wt"
    v1 = DocumentTable(
        id="rule",
        paths=["rules/*.yaml"],
        schema_path=SchemaRef(source="schemas", path="rule.schema.yaml", ref="v1"),
    )
    v2 = DocumentTable(
        id="rule",
        paths=["rules/*.yaml"],
        schema_path=SchemaRef(source="schemas", path="rule.schema.yaml", ref="v2"),
    )
    served = make_served_source(
        id="sample",
        root=clone,
        config=make_source_config(documents=[v1]),
        schemas={"rule": {"type": "object", "required": ["a"]}},
    )
    reloaded = make_served_source(
        id="sample",
        root=worktree,
        config=make_source_config(documents=[v2]),
        schemas={"rule": {"type": "object", "required": ["b"]}},
    )
    in_clone = make_target(served)
    in_worktree = make_target(reloaded, base=worktree, worktree=worktree)
    # 実行
    first = document_store.schema(in_clone, "rule")
    second = document_store.schema(in_worktree, "rule")
    third = document_store.schema(in_clone, "rule")
    # 検証
    assert first["required"] == ["a"]
    assert second["required"] == ["b"]
    assert third["required"] == ["a"]


def test_document_store_schema_when_ref(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """`$ref` を解いて返す（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "schemas/共通.schema.yaml": "$defs:\n  markdown:\n    type: string\n    title: Markdown\n",
        },
    )
    documents = [
        DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
        )
    ]
    raw = {"properties": {"body": {"$ref": "共通.schema.yaml#/$defs/markdown"}}}
    source = make_served_source(
        root=root, config=make_source_config(documents=documents), schemas={"rules": raw}
    )
    # 実行
    result = document_store.schema(make_target(source), "rules")
    # 検証
    assert dig(result, "properties", "body") == {"type": "string", "title": "Markdown"}


def test_document_store_schema_when_revision(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """リビジョンのスキーマは commit でキャッシュし、書き出さない（正常系）。"""
    # 準備
    root = git_repo(
        {"rules/a.yaml": "id: a\n", "schemas/rule.schema.yaml": "type: object\nrequired: [id]\n"}
    )
    first = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"schemas/rule.schema.yaml": "type: object\nrequired: [id, name]\n"})
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=first)
    calls: list[str] = []
    original = document_store.snapshots.checkout

    def recording(repo_root: Path, commit: str) -> Path:
        calls.append(commit)
        return original(repo_root, commit)

    monkeypatch.setattr(document_store.snapshots, "checkout", recording)
    # 実行
    results = [document_store.schema(target, "rules"), document_store.schema(target, "rules")]
    # 検証
    assert [result["required"] for result in results] == [["id"], ["id"]]
    assert calls == []


def test_document_store_schema_when_revision_shared_repo(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """同じリポジトリで root の違う配信元のスキーマを取り違えない（正常系）。"""
    # 準備
    repo = git_repo(
        {
            "docs/schemas/rule.schema.yaml": "type: object\nrequired: [docs]\n",
            "dev/schemas/rule.schema.yaml": "type: object\nrequired: [dev]\n",
        }
    )
    head = run_git(repo, "rev-parse", "HEAD").strip()
    docs = _git_source(
        repo / "docs", repo, make_source_config, make_served_source, source_id="docs"
    )
    dev = _git_source(repo / "dev", repo, make_source_config, make_served_source, source_id="dev")
    # 実行
    from_docs = document_store.schema(make_target(docs, ref="develop", commit=head), "rules")
    from_dev = document_store.schema(make_target(dev, ref="develop", commit=head), "rules")
    # 検証
    assert from_docs["required"] == ["docs"]
    assert from_dev["required"] == ["dev"]


def test_document_store_schema_when_sqlite(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite の表の行は組み立て時のスキーマを返す（正常系）。"""
    # 準備
    declaration = {
        "$ref": "#/$defs/node",
        "$defs": {"node": {"properties": {"children": {"items": {"$ref": "#/$defs/node"}}}}},
    }
    column = {"name": "tree", "type": "json", "description": "木", "json": {"schema": declaration}}
    table = DocumentTable.model_validate(
        {"id": "notes_db", "sqlite": {"file": "x.db", "table": "notes", "columns": [column]}}
    )
    source = make_served_source(
        root=tmp_path / "clone", config=make_source_config(documents=[table])
    )
    worktree = tmp_path / "wt"
    targets = [make_target(source), make_target(source, base=worktree, worktree=worktree)]
    # 実行
    with caplog.at_level(logging.WARNING):
        first = [document_store.schema(target, "notes_db") for target in targets]
        once = len(caplog.records)
        second = [document_store.schema(target, "notes_db") for target in targets]
    # 検証
    assert [
        "children" in as_yaml_object(dig(s, "properties", "tree", "properties")) for s in first
    ] == [
        True,
        True,
    ]
    assert second == first
    assert len(caplog.records) == once


def _row_schema_source(
    root: Path,
    notes_schema: YamlObject,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """ファイル 1 つが 1 文書の行 rules と、管理用の YAML の行 notes を持つ配信元を返す。"""
    documents = [
        DocumentTable(id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"),
        DocumentTable(
            id="notes",
            paths=["notes/files.yaml"],
            schema_path="schemas/files.schema.yaml",
            records="files",
            body_file="path",
        ),
    ]
    rule_schema = {"type": "object", "required": ["id"]}
    return make_served_source(
        root=root,
        config=make_source_config(documents=documents),
        schemas={"rules": rule_schema, "notes": notes_schema},
    )


def test_document_store_row_schema(
    document_store: DocumentStore,
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """ファイル 1 つが 1 文書の行はそのまま（正常系）。"""
    # 準備
    source = _row_schema_source(
        tmp_path / "ws", {"type": "object"}, make_source_config, make_served_source
    )
    target = make_target(source)
    # 実行
    result = document_store.row_schema(target, "rules")
    # 検証
    assert result == document_store.schema(target, "rules")
    assert result == {"type": "object", "required": ["id"]}


def test_document_store_row_schema_when_records(
    document_store: DocumentStore,
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """records の行は 1 行のスキーマ（正常系）。"""
    # 準備
    files_schema = load_yaml(FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"))
    source = _row_schema_source(
        tmp_path / "ws", files_schema, make_source_config, make_served_source
    )
    # 実行
    result = document_store.row_schema(make_target(source), "notes")
    # 検証
    assert result["required"] == ["path"]
    assert (
        as_yaml_object(dig(result, "properties")).keys()
        == as_yaml_object(dig(files_schema, "properties", "files", "items", "properties")).keys()
    )
    assert (
        as_yaml_object(dig(result, "$defs")).keys()
        == as_yaml_object(dig(files_schema, "$defs")).keys()
    )


def test_document_store_row_schema_when_records_defs(
    document_store: DocumentStore,
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """records の行は最上位の $defs を残す（正常系）。"""
    # 準備（files の要素が、自分を指す循環する定義 node を参照する）
    node: YamlObject = {
        "type": "object",
        "properties": {"children": {"items": {"$ref": "#/$defs/node"}}},
    }
    notes_schema: YamlObject = {
        "type": "object",
        "properties": {"files": {"type": "array", "items": {"$ref": "#/$defs/node"}}},
        "$defs": {"node": node},
    }
    source = _row_schema_source(
        tmp_path / "ws", notes_schema, make_source_config, make_served_source
    )
    # 実行
    result = document_store.row_schema(make_target(source), "notes")
    # 検証
    assert result["$defs"] == {"node": node}
    assert dig(result, "properties", "children", "items") == {"$ref": "#/$defs/node"}


def test_document_store_row_schema_when_items_missing(
    document_store: DocumentStore,
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """1 行のスキーマを取り出せない（正常系）。"""
    # 準備
    notes_schema: YamlObject = {
        "type": "object",
        "required": ["files"],
        "properties": {"files": {"type": "array"}},
    }
    source = _row_schema_source(
        tmp_path / "ws", notes_schema, make_source_config, make_served_source
    )
    # 実行
    result = document_store.row_schema(make_target(source), "notes")
    # 検証
    assert result == {}


def test_document_store_row_schema_when_many_documents(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    git_calls: list[list[str]],
) -> None:
    """文書の数だけ呼んでも git を文書の数だけ起動しない（正常系）。"""
    # 準備
    files = {f"rules/r{i:02}.yaml": f"id: r{i:02}\n" for i in range(50)}
    files["schemas/rule.schema.yaml"] = "type: object\nrequired: [id]\n"
    root = git_repo(files)
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    documents = document_store.load(target).documents
    git_calls.clear()
    # 実行
    results = [document_store.row_schema(target, document.kind) for document in documents]
    # 検証
    assert len(results) == 50
    assert all(result["required"] == ["id"] for result in results)
    assert git_calls == []


def test_document_store_invalidate(document_store: DocumentStore, workspace: Target) -> None:
    """同じ大きさ・同じ更新日時の書き換え（正常系）。"""
    # 準備
    target_file = workspace.base / "rules" / "a.yaml"
    document_store.load(workspace)
    stat = target_file.stat()
    target_file.write_text("id: a\nname: Z\n", encoding="utf-8")
    os.utime(target_file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    document_store.invalidate([target_file])
    # 実行
    result = document_store.load(workspace)
    # 検証
    assert result.documents[0].data["name"] == "Z"


def test_document_store_invalidate_when_many_worktrees(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """ほかのワークツリーのキャッシュをたどらない（正常系）。"""
    # 準備
    clone = tmp_path / "clone"
    write_files(clone, {"rules/a.yaml": "id: a\nname: 本体\n"})
    source = make_served_source(
        id="sample", root=clone, config=make_source_config(documents=[RULES_TABLE])
    )
    worktrees = [clone / ".claude" / "worktrees" / f"w{n:02d}" for n in range(30)]
    targets = [make_target(source, base=w, worktree=w) for w in worktrees]
    [write_files(w, {"rules/a.yaml": "id: a\nname: A\n"}) for w in worktrees]
    [document_store.load(t) for t in targets]
    edited = worktrees[0] / "rules" / "a.yaml"
    stat = edited.stat()
    edited.write_text("id: a\nname: Z\n", encoding="utf-8")
    os.utime(edited, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    document_store.invalidate([edited])
    # 実行
    with ExecutionSlots().request("search_docs") as record:
        result = document_store.load(targets[0])
    # 検証
    assert result.documents[0].data["name"] == "Z"
    assert record.scanned == 1


def test_document_store_location(
    document_store: DocumentStore,
    workspace: Target,
    tmp_path: Path,
    make_document: Callable[..., Document],
) -> None:
    """作業ツリーと body_file（正常系）。"""
    # 準備
    plain = make_document(path="rules/a.yaml", body_path=None)
    code = make_document(id="src/a", path="src/files.yaml", body_path="src/a.py")
    # 実行
    plain_location = document_store.location(workspace, plain)
    code_location = document_store.location(workspace, code)
    # 検証
    assert plain_location == str(tmp_path / "ws" / "rules" / "a.yaml")
    assert code_location == str(tmp_path / "ws" / "src" / "a.py")


def test_document_store_location_when_worktree(
    document_store: DocumentStore,
    workspace: Target,
    tmp_path: Path,
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """ワークツリー（正常系）。"""
    # 準備
    worktree = tmp_path / "ws" / ".claude" / "worktrees" / "x"
    target = make_target(workspace.source, base=worktree, worktree=worktree)
    document = make_document(path="rules/a.yaml", body_path=None)
    # 実行
    result = document_store.location(target, document)
    # 検証
    assert result == str(worktree / "rules" / "a.yaml")


def test_document_store_location_when_ref(
    document_store: DocumentStore,
    workspace: Target,
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """リビジョン（正常系）。"""
    # 準備
    target = make_target(workspace.source, ref="HEAD")
    document = make_document(path="rules/a.yaml", body_path=None)
    # 実行
    result = document_store.location(target, document)
    # 検証
    assert result is None


def _merged_repo(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Path:
    """`feature` に `main` をマージした commit（OCT_03）で `rules/m.yaml` を追加し、作業ツリーを `main` に戻したリポジトリを返す。"""
    root = git_repo({"rules/a.yaml": "id: a\n"}, branch="main", date=OCT_01)
    run_git(root, "checkout", "-b", "feature")
    write_files(root, {"rules/b.yaml": "id: b\n"})
    run_git(root, "add", "-A")
    run_git(
        root, "commit", "-m", "b", env={"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    )
    run_git(root, "checkout", "main")
    write_files(root, {"rules/c.yaml": "id: c\n"})
    run_git(root, "add", "-A")
    run_git(
        root, "commit", "-m", "c", env={"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    )
    run_git(root, "checkout", "feature")
    run_git(root, "merge", "--no-ff", "--no-commit", "main")
    write_files(root, {"rules/m.yaml": "id: m\n"})
    run_git(root, "add", "-A")
    run_git(
        root, "commit", "-m", "merge", env={"GIT_AUTHOR_DATE": OCT_03, "GIT_COMMITTER_DATE": OCT_03}
    )
    run_git(root, "checkout", "main")
    return root


def test_document_store_file_updated_when_ref(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """マージ commit で追加したファイルの日時（正常系）。"""
    # 準備
    root = _merged_repo(git_repo, run_git, write_files)
    source = _page_source(root, make_source_config, make_served_source)
    target = make_target(source, ref="feature")
    # 実行
    result = document_store.file_updated(target, "rules/m.yaml")
    # 検証
    assert result == datetime.fromisoformat(OCT_03)
    assert not (root / "rules" / "m.yaml").exists()


def test_document_store_file_updated_when_ref_and_no_dates(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """リビジョンに日時を持たないパス（正常系）。"""
    # 準備
    root = _merged_repo(git_repo, run_git, write_files)
    source = _page_source(root, make_source_config, make_served_source)
    target = make_target(source, ref="feature")
    # 実行
    result = document_store.file_updated(target, "rules/none.yaml")
    # 検証
    assert result == datetime.fromisoformat(OCT_03)


def test_document_store_file_updated_when_not_git(
    document_store: DocumentStore,
    workspace: Target,
) -> None:
    """Git の管理外（正常系）。"""
    # 準備
    path = "rules/a.yaml"
    # 実行
    result = document_store.file_updated(workspace, path)
    # 検証
    assert result is None


def test_store_schema_when_paths_base_set(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """基準のフォルダが上でもスキーマは設定ファイルのフォルダから読む（正常系）。"""
    # 準備
    repo = git_repo(
        {"content/node-docs/brain/note.schema.yaml": "type: object\nrequired: [brain]\n"}
    )
    head = run_git(repo, "rev-parse", "HEAD").strip()
    worktree = tmp_path / "wt"
    run_git(repo, "worktree", "add", "-b", "feat/x", str(worktree))
    documents = [DocumentTable(id="notes", paths=["docs/*.yaml"], schema_path="note.schema.yaml")]
    source = make_served_source(
        root=repo,
        config_dir=PurePosixPath("content/node-docs/brain"),
        config=make_source_config(documents=documents),
        is_git=True,
        repo_root=repo,
        schemas={"notes": {"type": "object"}},
    )
    in_worktree = make_target(source, base=worktree, worktree=worktree)
    at_ref = make_target(source, ref="develop", commit=head)
    # 実行
    from_worktree = document_store.schema(in_worktree, "notes")
    from_ref = document_store.schema(at_ref, "notes")
    # 検証
    assert from_worktree["required"] == ["brain"]
    assert from_ref["required"] == ["brain"]


@pytest.fixture
def worktree_target(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Target:
    """行 `rules`（YAML 2 件）をワークツリー x に持つ配信元の、ワークツリー x の読む場所を返す。"""
    clone = tmp_path / "clone"
    worktree = clone / ".claude" / "worktrees" / "x"
    write_files(clone, {"rules/a.yaml": "id: a\nname: 本体\n"})
    write_files(worktree, {"rules/a.yaml": "id: a\nname: A\n", "rules/b.yaml": "id: b\nname: B\n"})
    source = make_served_source(
        id="sample", root=clone, config=make_source_config(documents=[RULES_TABLE])
    )
    return make_target(source, base=worktree, worktree=worktree)


def _count_calls(monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str) -> list[object]:
    """モジュールの関数を本物を包んで差し替え、呼ばれた引数の並びを返す。"""
    calls: list[object] = []
    original = getattr(module, name)

    def _wrapped(*args: object, **kwargs: object) -> object:
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, _wrapped)
    return calls


def test_document_store_has_worktree(
    document_store: DocumentStore, worktree_target: Target
) -> None:
    """読み込んだ後だけ True（正常系）。"""
    # 準備
    before = document_store.has_worktree(worktree_target)
    # 実行
    document_store.load(worktree_target)
    after = document_store.has_worktree(worktree_target)
    document_store.clear()
    cleared = document_store.has_worktree(worktree_target)
    # 検証
    assert before is False
    assert after is True
    assert cleared is False


def test_document_store_load_when_worktree_cached(
    document_store: DocumentStore,
    worktree_target: Target,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ワークツリーは 2 回目からたどり直さない（正常系）。"""
    # 準備
    walks = _count_calls(monkeypatch, worktree_walks_module, "walk_tree")
    collects = _count_calls(monkeypatch, worktree_walks_module, "collect_files")
    caplog.set_level(logging.INFO)
    # 実行
    first = document_store.load(worktree_target)
    second = document_store.load(worktree_target)
    # 検証
    assert len(walks) == 1
    assert len(collects) == 1
    assert caplog.text.count("文書を読み込んだ") == 1
    assert [document.data["name"] for document in first.documents] == ["A", "B"]
    assert [document.data["name"] for document in second.documents] == ["A", "B"]


def test_document_store_load_when_worktree_file_added(
    document_store: DocumentStore,
    worktree_target: Target,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ファイルを足したフォルダをたどり直す（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    document_store.load(worktree_target)
    rules = worktree_target.base / "rules"
    (rules / "c.yaml").write_text("id: c\nname: C\n", encoding="utf-8")
    stat = rules.stat()
    os.utime(rules, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    # 実行
    result = document_store.load(worktree_target)
    # 検証
    logs = [r.getMessage() for r in caplog.records if "文書を読み込んだ" in r.getMessage()]
    assert [document.id for document in result.documents] == ["a", "b", "c"]
    assert len(logs) == 2
    assert "parsed=1 stored=0 shared=0" in logs[1]


def test_document_store_load_when_worktree_concurrent(
    document_store: DocumentStore,
    worktree_target: Target,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じワークツリーの並行の呼び出しは 1 回だけたどる（正常系）。"""
    # 準備
    calls: list[Path] = []
    entered = threading.Event()
    release = threading.Event()
    original = worktree_walks_module.walk_tree

    def _blocking(root: Path) -> tuple[list[str], dict[str, int]]:
        calls.append(root)
        entered.set()
        release.wait(timeout=10)
        return original(root)

    monkeypatch.setattr(worktree_walks_module, "walk_tree", _blocking)
    results: list[list[str]] = []

    def _load() -> None:
        loaded = document_store.load(worktree_target)
        results.append([document.id for document in loaded.documents])

    first = threading.Thread(target=_load)
    second = threading.Thread(target=_load)
    # 実行
    first.start()
    entered.wait(timeout=10)
    second.start()
    release.set()
    first.join(timeout=10)
    second.join(timeout=10)
    # 検証
    assert len(calls) == 1
    assert results == [["a", "b"], ["a", "b"]]


def test_document_store_schema_when_startup_cached(
    document_store: DocumentStore,
    workspace: Target,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """起動時のスキーマを解き直さない（正常系）。"""
    # 準備
    calls = _count_calls(monkeypatch, schema_module, "resolve_schema_refs")
    # 実行
    document_store.schema(workspace, "rules")
    document_store.schema(workspace, "rules")
    once = len(calls)
    document_store.clear()
    document_store.schema(workspace, "rules")
    # 検証
    assert once == 1
    assert len(calls) == 2


def test_document_store_load_when_worktrees_over_keep(
    tmp_path: Path,
    worktree_target: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上限を超えたワークツリーの記録を古く使ったものから捨てる（正常系）。"""
    # 準備
    monkeypatch.setattr(worktree_walks_module, "WORKTREE_KEEP", 1)
    document_store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    other = worktree_target.base.parent / "y"
    write_files(other, {"rules/a.yaml": "id: a\nname: Y\n"})
    other_target = make_target(worktree_target.source, base=other, worktree=other)
    # 実行
    document_store.load(worktree_target)
    document_store.load(other_target)
    # 検証
    assert document_store.has_worktree(worktree_target) is False
    assert document_store.has_worktree(other_target) is True


def test_document_store_schema_when_cleared_during_resolve(
    document_store: DocumentStore,
    workspace: Target,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解いている間に clear されたスキーマは記録しない（正常系）。"""
    # 準備
    calls: list[object] = []
    original = schema_cache_module.startup_schema

    def clearing(source: ServedSource, table: DocumentTable) -> YamlObject:
        calls.append(table.id)
        resolved = original(source, table)
        document_store.clear()
        return resolved

    monkeypatch.setattr(schema_cache_module, "startup_schema", clearing)
    # 実行
    document_store.schema(workspace, "rules")
    document_store.schema(workspace, "rules")
    # 検証
    assert calls == ["rules", "rules"]


def _load_in_thread(store: DocumentStore, target: Target, gate: BackgroundGate) -> list[Document]:
    """別のスレッドを関所の裏の処理のスレッドにして文書を集め、集めた文書を返す。"""
    found: list[Document] = []

    def work() -> None:
        with gate.background():
            found.extend(store.load(target).documents)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(timeout=30)
    return found


def test_document_store_load_when_background(tmp_path: Path, workspace: Target) -> None:
    """裏の処理のスレッドでは、要求の応答中はファイルごとに休む（正常系）。"""
    # 準備
    background_slept: list[float] = []
    foreground_slept: list[float] = []
    background_gate = BackgroundGate(sleep=background_slept.append)
    foreground_gate = BackgroundGate(sleep=foreground_slept.append)
    background_store = DocumentStore(SnapshotStore(tmp_path / "s1"), gate=background_gate)
    foreground_store = DocumentStore(SnapshotStore(tmp_path / "s2"), gate=foreground_gate)
    # 実行
    with background_gate.foreground():
        background_found = _load_in_thread(background_store, workspace, background_gate)
    with foreground_gate.foreground():
        foreground_found = foreground_store.load(workspace).documents
    # 検証
    assert len(background_slept) >= 3
    assert foreground_slept == []
    assert len(background_found) == 4
    assert len(foreground_found) == 4


NOTES_TABLE = DocumentTable(
    id="notes",
    paths=["notes/files.yaml"],
    schema_path="schemas/rule.schema.yaml",
    records="files",
    body_file="path",
)


def _recording_checkout(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """本物のリビジョンの書き出しを包んで書き出した commit を記録し、その並びを返す。"""
    calls: list[str] = []
    real = SnapshotStore.checkout

    def recording(self: SnapshotStore, repo_root: Path, commit: str) -> Path:
        calls.append(commit)
        return real(self, repo_root, commit)

    monkeypatch.setattr(SnapshotStore, "checkout", recording)
    return calls


def _recording_collect_files(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """本物の『ファイルの収集』を包んで呼ばれた行の ID を記録し、その並びを返す。"""
    calls: list[str] = []
    real = loader_module.collect_files

    def recording(root: Path, table: DocumentTable, **kwargs: object) -> object:
        calls.append(table.id)
        return cast("Callable[..., object]", real)(root, table, **kwargs)

    for module in (file_cache_module, revision_cache_module, worktree_walks_module):
        monkeypatch.setattr(module, "collect_files", recording)
    return calls


def test_document_store_load_when_ref_not_exported(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """リビジョンを書き出さずに読む（正常系）。"""
    # 準備
    root = git_repo(
        {
            "rules/a.yaml": "id: a\nname: A\n",
            "notes/files.yaml": "files:\n  - path: x.md\n",
            "notes/x.md": "# X\n",
        },
        date=OCT_01,
    )
    first = run_git(root, "rev-parse", "HEAD").strip()
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[RULES_TABLE, NOTES_TABLE], default_ref="develop"),
    )
    target = make_target(source, ref="develop", commit=first)
    checkouts = _recording_checkout(monkeypatch)
    # 実行
    revision = DocumentStore(SnapshotStore(tmp_path / "snapshots-ref")).load(target)
    checked_out = DocumentStore(SnapshotStore(tmp_path / "snapshots-base")).load(
        make_target(source)
    )
    # 検証
    assert checkouts == []
    assert revision.documents == checked_out.documents
    assert [document.body for document in revision.documents if document.kind == "notes"] == [
        "# X\n"
    ]


def test_document_store_load_when_ref_symlink(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """シンボリックリンクは作業ツリーと同じくリンク先の内容で読む（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "name: A\n"})
    os.symlink("a.yaml", root / "rules" / "b.yaml")
    os.symlink("missing.yaml", root / "rules" / "c.yaml")
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "links")
    commit = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=commit)
    # 実行
    revision = DocumentStore(SnapshotStore(tmp_path / "snapshots-ref")).load(target)
    checked_out = DocumentStore(SnapshotStore(tmp_path / "snapshots-base")).load(
        make_target(source)
    )
    # 検証
    assert [(document.path, document.data) for document in revision.documents] == [
        ("rules/a.yaml", {"name": "A"}),
        ("rules/b.yaml", {"name": "A"}),
    ]
    assert [(document.path, document.data) for document in checked_out.documents] == [
        ("rules/a.yaml", {"name": "A"}),
        ("rules/b.yaml", {"name": "A"}),
    ]


def test_document_store_load_when_ref_not_utf8(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """UTF-8 で読めないファイル（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\n"})
    (root / "rules" / "x.yaml").write_bytes("name: 日本\n".encode("shift_jis"))
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "sjis")
    commit = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    result = store.load(make_target(source, ref="develop", commit=commit))
    # 検証
    assert [(problem.path, problem.reason) for problem in result.problems] == [
        ("rules/x.yaml", "unreadable")
    ]


def test_document_store_load_when_collected_reused(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    commit_all: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じ commit の 2 回目は集め直さない（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"rules/c.yaml": "id: c\n"})
    source = _git_source(root, root, make_source_config, make_served_source)
    calls = _recording_collect_files(monkeypatch)
    first_result = document_store.load(make_target(source, ref="develop", commit=first))
    calls.clear()
    # 実行
    second_result = document_store.load(make_target(source, ref="develop", commit=first))
    second_calls = list(calls)
    third_result = document_store.load(make_target(source, ref="develop", commit=second))
    # 検証
    assert second_calls == []
    assert second_result.documents == first_result.documents
    assert calls == ["rules"]
    assert sorted(document.id for document in third_result.documents) == ["a", "b", "c"]


def test_document_store_load_when_revision_load_reused(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """交互に届く 2 つの commit を照合し直さない（正常系）。"""
    # 準備
    root, first, second = _two_commits(git_repo, write_files, run_git)
    source = _git_source(root, root, make_source_config, make_served_source)
    collected = _recording_collect_files(monkeypatch)
    loaded = _recording_parse_text(monkeypatch)
    first_result = document_store.load(make_target(source, ref="develop", commit=first))
    second_result = document_store.load(make_target(source, ref="develop", commit=second))
    collected.clear()
    loaded.clear()
    # 実行
    third_result = document_store.load(make_target(source, ref="develop", commit=first))
    fourth_result = document_store.load(make_target(source, ref="develop", commit=second))
    # 検証
    assert collected == []
    assert loaded == []
    assert third_result is first_result
    assert fourth_result is second_result


def test_document_store_load_when_revision_loads_over_keep(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上限を超えた読み込みの結果を最も前に使用したものから捨てる（正常系）。"""
    # 準備
    root, first, second = _two_commits(git_repo, write_files, run_git)
    source = _git_source(root, root, make_source_config, make_served_source)
    monkeypatch.setattr(revision_loads_module, "REVISION_LOAD_KEEP", 1)
    document_store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    # 実行
    first_result = document_store.load(make_target(source, ref="develop", commit=first))
    document_store.load(make_target(source, ref="develop", commit=second))
    third_result = document_store.load(make_target(source, ref="develop", commit=first))
    # 検証
    assert third_result is not first_result
    assert third_result.documents == first_result.documents


def test_document_store_load_when_revision_load_files_given(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """たどったファイルを渡した読み込みは保持した結果を使用しない（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    first_result = document_store.load(target)
    # 実行
    second_result = document_store.load(target, files=["rules/a.yaml"])
    third_result = document_store.load(target)
    # 検証
    assert second_result is not first_result
    assert third_result is first_result


def _page_source(
    root: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """行 rules・管理用の YAML の行 notes・records の行 terms を持つ Git の配信元を返す。"""
    documents = [
        RULES_TABLE,
        DocumentTable(
            id="notes",
            paths=["notes/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
        DocumentTable(
            id="terms",
            paths=["terms.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="terms",
        ),
    ]
    return make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=documents, default_ref="develop"),
    )


@pytest.mark.parametrize(
    ("page", "doc_id", "expected"),
    [
        pytest.param("rules/a", None, ("rules/a.yaml", "a"), id="page_path"),
        pytest.param("rules/a.yaml", None, ("rules/a.yaml", "a"), id="file_path"),
        pytest.param(
            "notes/guide.md", None, ("notes/files.yaml", "notes/guide.md"), id="body_path"
        ),
        pytest.param("terms.yaml", "term-2", ("terms.yaml", "term-2"), id="doc_id"),
        pytest.param("no/such", None, None, id="missing"),
    ],
)
@pytest.mark.parametrize(
    "ref", [pytest.param("develop", id="ref"), pytest.param(None, id="worktree")]
)
def test_document_store_find_page(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    page: str,
    doc_id: str | None,
    expected: tuple[str, str] | None,
    ref: str | None,
) -> None:
    """文書のページの特定と同じ文書を返却する（正常系）。"""
    # 準備
    root = git_repo(
        {
            "rules/a.yaml": "id: a\n",
            "notes/files.yaml": "files:\n  - path: guide.md\n",
            "notes/guide.md": "# Guide\n",
            "terms.yaml": "terms:\n  - id: term-1\n  - id: term-2\n",
        }
    )
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _page_source(root, make_source_config, make_served_source)
    target = make_target(source, ref=ref, commit=head)
    # 実行
    found = document_store.find_page(target, page, doc_id=doc_id)
    # 検証
    assert (None if found is None else (found.path, found.id)) == expected


PAGE_FILES = {
    "rules/a.yaml": "id: a\n",
    "rules/b.yaml": "id: b\n",
}


def test_document_store_find_page_when_revision_not_loaded(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """読み込みの結果を保持していない commit でも書き出さず全文書を読み込まない（正常系）。"""
    # 準備
    root = git_repo(PAGE_FILES)
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    checkouts = _recording_checkout(monkeypatch)
    gets: list[object] = []
    real_get = revision_loads_module.RevisionLoads.get

    def recording_get(
        self: revision_loads_module.RevisionLoads,
        group: tuple[Path, str],
        key: tuple[str, tuple[str, ...]],
        load: Callable[[], LoadResult],
    ) -> RevisionLoad:
        gets.append(key)
        return real_get(self, group, key, load)

    monkeypatch.setattr(revision_loads_module.RevisionLoads, "get", recording_get)
    # 実行
    found = document_store.find_page(target, "rules/a")
    # 検証
    assert found is not None
    assert found.path == "rules/a.yaml"
    assert checkouts == []
    assert gets == []


def test_document_store_find_page_when_revision_missing(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """無いパスは全文書を blob から読み込んで確認する（正常系）。"""
    # 準備
    root = git_repo(PAGE_FILES)
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    checkouts = _recording_checkout(monkeypatch)
    collected = _recording_collect_files(monkeypatch)
    # 実行
    found = document_store.find_page(target, "no/such")
    collected_after_find = list(collected)
    loaded = document_store.load(target)
    # 検証
    assert found is None
    assert checkouts == []
    assert collected == collected_after_find
    assert [document.path for document in loaded.documents] == ["rules/a.yaml", "rules/b.yaml"]


def test_document_store_find_page_when_revision_loaded(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保持した読み込みの結果があれば索引で引く（正常系）。"""
    # 準備
    root = git_repo(PAGE_FILES)
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    document_store.load(target)
    calls = _count_calls(monkeypatch, store_module, "find_revision_page")
    # 実行
    found = document_store.find_page(target, "rules/a")
    # 検証
    assert found is not None
    assert found.path == "rules/a.yaml"
    assert calls == []


def test_document_store_file_text_when_ref(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """リビジョンのファイルを書き出さずに返却する（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()
    write_files(root, {"rules/a.yaml": "id: changed\n"})
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    checkouts = _recording_checkout(monkeypatch)
    # 実行
    texts = [
        document_store.file_text(target, "rules/a.yaml"),
        document_store.file_text(target, "no/such.yaml"),
    ]
    # 検証
    assert texts == ["id: a\n", None]
    assert checkouts == []


def test_document_store_file_text(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """読むフォルダのファイルを返却する（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"rules/a.yaml": "id: a\n"})
    (root / "rules" / "b.yaml").write_bytes(b"\xff\xfe\x00")
    source = make_served_source(root=root, config=make_source_config(documents=[RULES_TABLE]))
    target = make_target(source)
    # 実行
    texts = [
        document_store.file_text(target, "rules/a.yaml"),
        document_store.file_text(target, "rules/b.yaml"),
        document_store.file_text(target, "no/such.yaml"),
    ]
    # 検証
    assert texts == ["id: a\n", None, None]


def test_document_store_file_updated_when_ref_and_path_only(
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """リビジョンの日時をそのファイルのみで求める（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\n"}, date=OCT_01)
    head = commit_all(root, {"rules/b.yaml": "id: b\n"}, date=OCT_03)
    source = _git_source(root, root, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    pathspecs: list[object] = []
    real = query_module.file_dates

    def recording(work_root: Path, **kwargs: object) -> object:
        pathspecs.append(kwargs.get("pathspec"))
        return cast("Callable[..., object]", real)(work_root, **kwargs)

    monkeypatch.setattr(dates_cache_module, "file_dates", recording)
    # 実行
    result = document_store.file_updated(target, "rules/a.yaml")
    # 検証
    assert result == datetime.fromisoformat(OCT_01)
    assert pathspecs == [["rules/a.yaml"]]


def test_load_when_sqlite_rows(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_notes_db: Callable[..., Path],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """SQLite の表を指す行の文書を、ワークツリーとリビジョンによらずクローン本体のファイルから加える（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\nname: A\n"}, date=OCT_01)
    first = run_git(root, "rev-parse", "HEAD").strip()
    worktree = tmp_path / "wt"
    run_git(root, "worktree", "add", "-b", "feat", str(worktree))
    make_notes_db(root)
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[RULES_TABLE, notes_db_table()], default_ref="develop"),
    )
    targets = [
        make_target(source),
        make_target(source, base=worktree, worktree=worktree),
        make_target(source, ref=first),
    ]
    # 実行
    results = [document_store.load(target) for target in targets]
    # 検証
    assert [[d.id for d in result.documents] for result in results] == [["a", "n1", "n2"]] * 3
    assert [result.documents[1].path for result in results] == ["data/notes.db"] * 3
    assert [result.problems for result in results] == [[], [], []]


def test_load_when_sqlite_unopenable(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """開けない SQLite の行は文書を持たず、ほかの行は返す（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"rules/a.yaml": "id: a\nname: A\n"})
    source = make_served_source(
        root=root, config=make_source_config(documents=[RULES_TABLE, notes_db_table()])
    )
    # 実行
    result = document_store.load(make_target(source))
    # 検証
    assert [d.id for d in result.documents] == ["a"]
    assert len(result.problems) == 1
    assert result.problems[0].path == "data/notes.db"
    assert result.problems[0].reason == "unreadable"
    assert result.problems[0].detail.startswith("notes_db: ")


@pytest.fixture
def make_repo_target(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[[str], Target]:
    """配信元の ID を受けて、本文の大きさが同じ文書 2 件を持つ git の配信元の、`develop` の読む場所を作る関数を返す。"""

    def _make(source_id: str) -> Target:
        body = "x" * 1000
        root = git_repo(
            {
                "rules/a.yaml": f"id: a\nname: {body}\n",
                "rules/b.yaml": f"id: b\nname: {body}\n",
            },
            name=source_id,
        )
        source = _git_source(
            root, root, make_source_config, make_served_source, source_id=source_id
        )
        return make_target(source, ref="develop", commit=run_git(root, "rev-parse", "HEAD").strip())

    return _make


def _held_sources(store: DocumentStore, kind: str) -> list[str | None]:
    """台帳が保持している、種類の単位の配信元の ID を返す。"""
    return [row.source for row in store.caches.usage().rows if row.kind == kind]


def test_document_store_load_when_cache_over_limit(
    tmp_path: Path, make_repo_target: Callable[[str], Target]
) -> None:
    """上限を超えたら、最も前に使用した配信元のリビジョンの文書を破棄する（正常系）。"""
    # 準備
    a, b, c = make_repo_target("a"), make_repo_target("b"), make_repo_target("c")
    # 文書 1 件は 7 KB 前後: 配信元 2 つ（4 件）は収まり、3 つ（6 件）は収まらない
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"), cache_max_bytes=36_000)
    # 実行
    store.load(a)
    first = store.load(b)
    store.load(a)
    store.load(c)
    held = _held_sources(store, "revision")
    second = store.load(b)
    # 検証
    assert held == ["a", "c"]
    assert second is not first
    assert second == first


def test_document_store_load_when_worktree_evicted(
    tmp_path: Path, worktree_target: Target, make_repo_target: Callable[[str], Target]
) -> None:
    """破棄したワークツリーは、次の読み込みで初めての読み込みとして再読み込みする（正常系）。"""
    # 準備
    other = make_repo_target("other")
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"), cache_max_bytes=16_000)
    first = store.load(worktree_target)
    before = store.has_worktree(worktree_target)
    # 実行
    store.load(other)
    evicted = store.has_worktree(worktree_target)
    second = store.load(worktree_target)
    # 検証
    assert before is True
    assert evicted is False
    assert second == first


def test_document_store_load_when_shared_between_worktree_and_revision(
    document_store: DocumentStore,
    make_repo_target: Callable[[str], Target],
    make_target: Callable[..., Target],
) -> None:
    """ワークツリーとリビジョンで内容が同じ文書を共有する（正常系）。"""
    # 準備
    revision = make_repo_target("sample")
    root = revision.source.root
    worktree = make_target(revision.source, base=root, worktree=root)
    first = document_store.load(worktree)
    before = document_store.caches.ledger.total
    # 実行
    second = document_store.load(revision)
    # 検証
    assert document_store.caches.ledger.total == before
    assert [document.id for document in second.documents] == ["a", "b"]
    assert second.documents[0] is first.documents[0]
    assert second.documents[1] is first.documents[1]


def test_document_store_load_when_evicted_while_used(
    tmp_path: Path, make_repo_target: Callable[[str], Target]
) -> None:
    """破棄した後も、使用中の結果は変わらない（正常系）。"""
    # 準備
    a, b = make_repo_target("a"), make_repo_target("b")
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"), cache_max_bytes=20_000)
    used = store.load(a)
    # 実行
    store.load(b)
    # 検証
    assert _held_sources(store, "revision") == ["b"]
    assert store.caches.ledger.total <= 20_000
    assert [document.id for document in used.documents] == ["a", "b"]
    assert [document.data["name"] for document in used.documents] == ["x" * 1000, "x" * 1000]


def test_document_store_find_page_when_sqlite_row_used(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_notes_db: Callable[..., Path],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    document_store: DocumentStore,
) -> None:
    """SQLite の表の行を参照した後に、文書を最後に使用したものにする（正常系）。"""
    # 準備
    root = git_repo({"rules/a.yaml": "id: a\nname: A\n"})
    make_notes_db(root)
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[RULES_TABLE, notes_db_table()], default_ref="develop"),
    )
    target = make_target(source, ref=run_git(root, "rev-parse", "HEAD").strip())
    # 実行
    result = document_store.find_page(target, "data/notes.db", doc_id="n1")
    # 検証
    assert result is not None
    assert result.id == "n1"
    last = document_store.caches.ledger.last()
    assert last is not None
    assert last[0].kind == "revision"
    assert _held_sources(document_store, "sqlite") == [source.id]


@pytest.fixture
def schema_worktree(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Target:
    """種類のスキーマが、まだ無い `common.schema.yaml` の定義を指すワークツリーの読む場所を返す。"""
    root = git_repo(
        {
            "rules/a.yaml": "id: a\nname: old\n",
            "schemas/rule.schema.yaml": (
                "properties:\n  name: {$ref: 'common.schema.yaml#/$defs/name'}\n"
            ),
        },
        date=OCT_01,
    )
    worktree = root / ".claude" / "worktrees" / "x"
    run_git(root, "worktree", "add", "-b", "feat/x", str(worktree))
    source = _git_source(root, root, make_source_config, make_served_source)
    return make_target(source, base=worktree, worktree=worktree)


def _common_schema(title: str) -> dict[str, str]:
    """`name` の定義の `title` を持つ参照先のスキーマのファイルを返す。"""
    return {"schemas/common.schema.yaml": f"$defs:\n  name: {{title: {title}}}\n"}


def test_document_store_load_when_only_committed(
    document_store: DocumentStore,
    schema_worktree: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """commit のみをした後に、変わった日時を返却する（正常系）。"""
    # 準備
    root = schema_worktree.base
    write_files(root, {"rules/b.yaml": "id: b\n"})
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "b")
    write_files(root, {"rules/a.yaml": "id: a\nname: new\n"})
    document_store.load(schema_worktree)
    calls = _recording_parse_text(monkeypatch)
    dates = {"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    run_git(root, "commit", "-am", "new", env=dates)
    # 実行
    result = document_store.load(schema_worktree)
    # 検証
    assert result.documents[0].updated == datetime.fromisoformat(OCT_02)
    assert calls == []


def test_document_store_schema_when_ref_target_changed(
    document_store: DocumentStore,
    schema_worktree: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """参照先のファイルのみを書き換えた後に、書き換えた後の定義で解く（正常系）。"""
    # 準備
    calls = _count_calls(monkeypatch, schema_cache_module, "resolve_schema_refs")
    write_files(schema_worktree.base, _common_schema("before"))
    document_store.schema(schema_worktree, "rules")
    write_files(schema_worktree.base, _common_schema("after change"))
    # 実行
    changed = document_store.schema(schema_worktree, "rules")
    again = document_store.schema(schema_worktree, "rules")
    # 検証
    assert dig(changed, "properties", "name") == {"title": "after change"}
    assert again is changed
    assert len(calls) == 2


def test_document_store_schema_when_ref_target_created(
    document_store: DocumentStore,
    schema_worktree: Target,
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """無かった参照先を作成した後に、作成した定義で解く（正常系）。"""
    # 準備
    missing = document_store.schema(schema_worktree, "rules")
    write_files(schema_worktree.base, _common_schema("created"))
    # 実行
    created = document_store.schema(schema_worktree, "rules")
    # 検証
    assert dig(missing, "properties", "name") == {"$ref": "common.schema.yaml#/$defs/name"}
    assert dig(created, "properties", "name") == {"title": "created"}


def test_document_store_schema_when_ref_target_invalidated(
    document_store: DocumentStore,
    schema_worktree: Target,
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """参照先の同じ大きさ・同じ更新日時の書き換え（正常系）。"""
    # 準備
    write_files(schema_worktree.base, _common_schema("aaa"))
    path = schema_worktree.base / "schemas" / "common.schema.yaml"
    before = path.stat()
    document_store.schema(schema_worktree, "rules")
    write_files(schema_worktree.base, _common_schema("bbb"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    # 実行
    document_store.invalidate([path])
    result = document_store.schema(schema_worktree, "rules")
    # 検証
    assert dig(result, "properties", "name") == {"title": "bbb"}


def test_document_store_load_when_kinds_after_head_moved(
    document_store: DocumentStore,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """一部の種類のみを読んだ後も、残りの種類の日時を付け直す（正常系）。"""
    # 準備
    files = {"rules/a.yaml": "id: a\n", "memos/m.yaml": "id: m\n"}
    root = git_repo(files, date=OCT_01)
    memos = DocumentTable(
        id="memos", paths=["memos/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[RULES_TABLE, memos], default_ref="develop"),
    )
    target = make_target(source)
    write_files(root, {"rules/a.yaml": "id: a\nname: A2\n", "memos/m.yaml": "id: m\nname: M2\n"})
    document_store.load(target)
    dates = {"GIT_AUTHOR_DATE": OCT_02, "GIT_COMMITTER_DATE": OCT_02}
    run_git(root, "commit", "-am", "second", env=dates)
    # 実行
    document_store.load(target, kinds=["rules"])
    result = document_store.load(target)
    # 検証
    assert [document.updated for document in result.documents] == [
        datetime.fromisoformat(OCT_02),
        datetime.fromisoformat(OCT_02),
    ]


def test_document_store_load_when_restarted(
    tmp_path: Path,
    workspace: Target,
    make_parse_store: Callable[..., ParseStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """別のストアが、保存した解析結果を使用する（正常系）。"""
    # 準備
    snapshots = SnapshotStore(tmp_path / "snapshots")
    first = DocumentStore(snapshots, parse_store=make_parse_store()).load(workspace)
    calls = _recording_parse_text(monkeypatch)
    # 実行
    second = DocumentStore(snapshots, parse_store=make_parse_store()).load(workspace)
    # 検証
    assert second.documents == first.documents
    assert calls == []
    assert second.counts.stored == 4


def test_document_store_load_when_body_changed_while_loading(
    document_store: DocumentStore, workspace: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """読み込み中に書き換えた本文のファイルを、次の読み込みで反映する（正常系）。"""
    # 準備
    body = workspace.base / "notes" / "x.md"
    rewrites = iter([lambda: body.write_text("# Z\n", encoding="utf-8")])
    real = WorktreeContents.body_sha

    def rewriting(self: WorktreeContents, path: str) -> str | None:
        sha = real(self, path)
        next(rewrites, lambda: 0)()
        return sha

    monkeypatch.setattr(WorktreeContents, "body_sha", rewriting)
    document_store.load(workspace)
    # 実行
    result = document_store.load(workspace)
    # 検証
    by_id = {document.id: document for document in result.documents}
    assert by_id["notes/x.md"].body == "# Z\n"


@pytest.fixture
def stored_store(tmp_path: Path, make_parse_store: Callable[..., ParseStore]) -> DocumentStore:
    """解析結果の保存先を持つ文書のストアを返す。"""
    return DocumentStore(SnapshotStore(tmp_path / "snapshots"), parse_store=make_parse_store())


def test_document_store_register(
    stored_store: DocumentStore,
    workspace: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """書き込んだファイルを次の読み込みで解析しない（正常系）。"""
    # 準備
    stored_store.load(workspace)
    index = workspace.base / "notes" / "files.yaml"
    write_files(
        workspace.base,
        {"notes/files.yaml": "files:\n  - path: x.md\n    name: 変更\n  - path: y.md\n"},
    )
    stored_store.invalidate([index])
    stored_store.register(workspace, [index], wait_sec=1)
    calls = _recording_parse_text(monkeypatch)
    # 実行
    result = stored_store.load(workspace)
    # 検証
    by_id = {document.id: document for document in result.documents}
    assert calls == []
    assert by_id["notes/x.md"].metadata["name"] == "変更"


def test_document_store_register_when_deleted(
    stored_store: DocumentStore,
    workspace: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除したファイルを飛ばす（正常系）。"""
    # 準備
    write_files(workspace.base, {"rules/b.yaml": "id: b\nname: B2\n"})
    deleted = workspace.base / "rules" / "a.yaml"
    deleted.unlink()
    calls = _recording_parse_text(monkeypatch)
    # 実行
    stored_store.register(workspace, [deleted, workspace.base / "rules" / "b.yaml"], wait_sec=1)
    # 検証
    assert calls == ["rules/b.yaml"]


def test_document_store_register_when_locked(
    tmp_path: Path,
    stored_store: DocumentStore,
    workspace: Target,
    write_files: Callable[[Path, dict[str, str]], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ロックを待ち切れなければ警告を残す（正常系）。"""
    # 準備
    stored_store.load(workspace)
    path = workspace.base / "rules" / "a.yaml"
    write_files(workspace.base, {"rules/a.yaml": "id: a\nname: 変更\n"})
    stored_store.invalidate([path])
    database = tmp_path / "parse-store.sqlite3"
    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        # 実行
        stored_store.register(workspace, [path], wait_sec=0.01)
    result = stored_store.load(workspace)
    # 検証
    assert caplog.text.count("解析結果を保存できない") == 1
    assert result.documents[0].data["name"] == "変更"


def test_document_store_register_when_failed(
    stored_store: DocumentStore,
    workspace: Target,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """例外を呼び出し元に送らない（正常系）。"""

    # 準備
    def failing(_self: ParseReader, *_args: object, **_kwargs: object) -> object:
        msg = "read failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(ParseReader, "read", failing)
    # 実行
    stored_store.register(workspace, [workspace.base / "rules" / "a.yaml"], wait_sec=1)
    # 検証
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
