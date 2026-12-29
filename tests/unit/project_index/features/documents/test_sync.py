from __future__ import annotations

import threading
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.access.types import Target
from project_index.features.documents import indexable as indexable_module
from project_index.features.documents import loader as loader_module
from project_index.features.documents import store as store_module
from project_index.features.documents import sync as sync_module
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.sources.types import DocumentTable, ServedSource, SourceConfig
from project_index.shared.background import BackgroundGate
from tests.unit.project_index.conftest import notes_db_table

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


RULES_TABLE = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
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

    for module in (indexable_module, loader_module, store_module, sync_module):
        monkeypatch.setattr(module, "walk_files", _walk, raising=False)
    return calls


def _sync_source(
    root: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """`metadata` の列の欠けを数える行 rules と、管理用の YAML の行 src を持つ配信元を返す。"""
    documents = [
        DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            metadata={"name": "title"},
        ),
        DocumentTable(
            id="src",
            paths=["src/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
    ]
    return make_served_source(root=root, config=make_source_config(documents=documents))


def test_check_sync(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """3 種のずれ（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\ntitle: A\n",
            "rules/b.yaml": "id: b\n",
            "src/files.yaml": "files:\n  - path: a.py\n  - path: c.py\n",
            "src/a.py": "a = 1\n",
            "src/d.py": "d = 4\n",
        },
    )
    source = _sync_source(root, make_source_config, make_served_source)
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.source_id == "sample"
    assert report.missing_refs == ["rules: b: name（title）"]
    assert report.unindexed_files == ["src: src/d.py"]
    assert len(report.missing_body_files) == 1
    assert report.missing_body_files[0].startswith("src/files.yaml: ")
    assert "c.py" in report.missing_body_files[0]


def test_check_sync_when_file_belongs_to_other_row(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """ほかの行の文書になるファイルを索引に無いファイルに数えない（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "files.yaml": "files:\n  - path: src/a.py\n",
            "src/a.py": "a = 1\n",
            "content/prompts/p.yaml": "id: p\n",
        },
    )
    documents = [
        DocumentTable(
            id="files",
            paths=["files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
        DocumentTable(
            id="prompts",
            paths=["content/prompts/**/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
        ),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unindexed_files == []


def test_check_sync_when_rows_share_file(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """2 つの行が同じファイルを文書にする（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "src/files.yaml": "files:\n  - path: a.yaml\n  - path: b.py\n  - path: c.py\n",
            "src/a.yaml": "id: src/a.yaml\n",
            "src/b.py": "b = 1\n",
            "src/c.py": "a = 1\n",
        },
    )
    documents = [
        DocumentTable(
            id="src",
            paths=["src/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
        DocumentTable(
            id="yaml",
            paths=["src/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
        ),
        DocumentTable(
            id="off",
            paths=["src/b.py"],
            schema_path="schemas/rule.schema.yaml",
            enabled=False,
        ),
        DocumentTable(
            id="py",
            paths=["src/c.py"],
            schema_path="schemas/rule.schema.yaml",
        ),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.duplicate_files == ["src/a.yaml: src・yaml", "src/c.py: src・py"]


def test_check_sync_when_ids_overlap(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """文書の ID が重なる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "docs/a.yaml": "id: a\n",
            "docs/b.yaml": "id: a\n",
            "notes/c.yaml": "id: a\n",
            "src/files.yaml": "files:\n  - path: a.yaml\n",
            "src/a.yaml": "id: src/a.yaml\n",
        },
    )
    documents = [
        DocumentTable(id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"),
        DocumentTable(id="notes", paths=["notes/*.yaml"], schema_path="schemas/rule.schema.yaml"),
        DocumentTable(
            id="src",
            paths=["src/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
        DocumentTable(id="yaml", paths=["src/a.yaml"], schema_path="schemas/rule.schema.yaml"),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.duplicate_ids == [
        "a: rules（docs/a.yaml）・rules（docs/b.yaml）",
        "a: rules（docs/a.yaml）・notes（notes/c.yaml）",
    ]


def test_check_sync_when_nested_index(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """深い管理用の YAML の範囲を直下の管理用の YAML で数えない（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "files.yaml": "files:\n  - path: README.md\n",
            "README.md": "# readme\n",
            "src/files.yaml": "files:\n  - path: a.py\n",
            "src/a.py": "a = 1\n",
            "src/b.py": "b = 2\n",
        },
    )
    documents = [
        DocumentTable(
            id="root",
            paths=["files.yaml"],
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
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unindexed_files == ["src: src/b.py"]


def test_check_sync_when_same_row_nested_index(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """同じ行の深い管理用の YAML の範囲も浅い管理用の YAML で数えない（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "notes/files.yaml": "files:\n  - path: x.md\n",
            "notes/x.md": "# x\n",
            "notes/a/files.yaml": "files:\n  - path: y.md\n",
            "notes/a/y.md": "# y\n",
            "notes/a/z.md": "# z\n",
        },
    )
    documents = [
        DocumentTable(
            id="notes",
            paths=["notes/**/files.yaml"],
            schema_path="schemas/rule.schema.yaml",
            records="files",
            body_file="path",
        ),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unindexed_files == ["notes: notes/a/z.md"]


def test_check_sync_when_clean(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """ずれが無い（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\ntitle: A\n",
            "rules/b.yaml": "id: b\ntitle: B\n",
            "src/files.yaml": "files:\n  - path: a.py\n  - path: d.py\n",
            "src/a.py": "a = 1\n",
            "src/d.py": "d = 4\n",
        },
    )
    source = _sync_source(root, make_source_config, make_served_source)
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.missing_refs == []
    assert report.unindexed_files == []
    assert report.missing_body_files == []
    assert report.unresolved_related == []


def test_check_sync_when_related_unresolved(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """どの文書にも当たらない関連（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "src/files.yaml": (
                "files:\n"
                "  - path: a.py\n"
                "    related:\n"
                "      - to: src/b.py\n"
                "      - to: src/z.py\n"
                "      - to: other-doc\n"
                "        source: other\n"
                "  - path: b.py\n"
            ),
            "src/a.py": "a = 1\n",
            "src/b.py": "b = 2\n",
        },
    )
    source = _sync_source(root, make_source_config, make_served_source)
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unresolved_related == ["src: src/a.py: src/z.py"]


def test_check_sync_when_common_key_mismatch(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """型に合わない共通のキーを文書のパスと宣言の順に並べる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"docs/b.yaml": 'id: b\nport: "8080"\ntags: x\n'})
    write_files(root, {"docs/a.yaml": "id: a\nname: 2024\n", "docs/c.yaml": "id: c\nname: c\n"})
    documents = [
        DocumentTable(id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml")
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.mismatched_common_keys == [
        "rules: a: name（int）",
        "rules: b: tags（str）",
        "rules: b: port（str）",
    ]
    loaded = document_store.load(Target(source, source.root, None, None, "read"))
    assert {"a", "b"} <= {document.id for document in loaded.documents}


def test_check_sync_when_alias_violation(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """エイリアスのキーの違反（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "terms/broken.yaml": "id: broken\nname: 壊れた用語\ndescription: 型の違う別名\naliases: 3\n"
        },
    )
    documents = [
        DocumentTable(
            id="terms",
            paths=["terms/*.yaml"],
            schema_path="schemas/term.schema.yaml",
            alias_type="term",
        )
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert [(item.doc, item.path) for item in report.alias_violations] == [
        ("terms/broken.yaml", "aliases")
    ]


def test_check_sync_when_walked_once(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    walk_calls: list[Path],
) -> None:
    """配信元のフォルダを 1 回だけたどる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\ntitle: A\n",
            "rules/b.yaml": "id: b\n",
            "src/files.yaml": "files:\n  - path: a.py\n  - path: c.py\n",
            "src/a.py": "a = 1\n",
            "src/d.py": "d = 4\n",
        },
    )
    source = _sync_source(root, make_source_config, make_served_source)
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert len(walk_calls) == 1
    assert report.missing_refs == ["rules: b: name（title）"]
    assert report.unindexed_files == ["src: src/d.py"]
    assert len(report.missing_body_files) == 1
    assert report.missing_body_files[0].startswith("src/files.yaml: ")
    assert "c.py" in report.missing_body_files[0]


def _root_table() -> DocumentTable:
    """直下の管理用の YAML を読む行を返す。"""
    return DocumentTable(
        id="root",
        paths=["files.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="files",
        body_file="path",
    )


_IGNORED_FILES = {"dist/app.js": "app\n", ".pytest_cache/x": "x\n", "docs/new.md": "# new\n"}


def test_check_sync_when_git_ignored(
    document_store: DocumentStore,
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """Git の配信元で Git が無視するファイルを数えない（正常系）。"""
    # 準備
    root = git_repo(
        {
            ".gitignore": "dist/\n.pytest_cache/\n",
            "files.yaml": "files:\n  - path: README.md\n  - path: .gitignore\n",
            "README.md": "# readme\n",
        }
    )
    write_files(root, _IGNORED_FILES)
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=[_root_table()]),
    )
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unindexed_files == ["root: docs/new.md"]


def test_check_sync_when_not_git_ignored(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git でない配信元では Git が無視するファイルも数える（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            ".gitignore": "dist/\n.pytest_cache/\n",
            "files.yaml": "files:\n  - path: README.md\n  - path: .gitignore\n",
            "README.md": "# readme\n",
            **_IGNORED_FILES,
        },
    )
    calls: list[Path] = []

    def _ignored_paths(path: Path) -> list[str]:
        calls.append(path)
        return []

    monkeypatch.setattr(sync_module, "ignored_paths", _ignored_paths)
    source = make_served_source(root=root, config=make_source_config(documents=[_root_table()]))
    # 実行
    report = sync_module.check_sync(document_store, source)
    # 検証
    assert report.unindexed_files == [
        "root: .pytest_cache/x",
        "root: dist/app.js",
        "root: docs/new.md",
    ]
    assert calls == []


def test_check_sync_when_background(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """裏の処理のスレッドでは、読み込みの外の処理も休みを挟んで進む（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(
        root,
        {
            "rules/a.yaml": "id: a\ntitle: A\n",
            "rules/b.yaml": "id: b\n",
            "rules/c.yaml": "id: c\ntitle: C\n",
            "src/files.yaml": "files:\n  - path: a.py\n",
            "src/a.py": "a = 1\n",
        },
    )
    source = _sync_source(root, make_source_config, make_served_source)
    expected = sync_module.check_sync(DocumentStore(SnapshotStore(tmp_path / "s0")), source)
    slept: list[float] = []
    gate = BackgroundGate(sleep=slept.append)
    store = DocumentStore(SnapshotStore(tmp_path / "s1"), gate=gate)
    in_unit: list[bool] = []
    original_missing = sync_module.missing_ref_fields
    original_unresolved = sync_module.unresolved_related

    def recording_missing(*args: object, **kwargs: object) -> object:
        in_unit.append(gate.in_unit)
        return cast("Callable[..., object]", original_missing)(*args, **kwargs)

    def recording_unresolved(*args: object, **kwargs: object) -> object:
        in_unit.append(gate.in_unit)
        return cast("Callable[..., object]", original_unresolved)(*args, **kwargs)

    monkeypatch.setattr(sync_module, "missing_ref_fields", recording_missing)
    monkeypatch.setattr(sync_module, "unresolved_related", recording_unresolved)
    reports: list[object] = []

    def work() -> None:
        with gate.background():
            reports.append(sync_module.check_sync(store, source))

    # 実行
    with gate.foreground():
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(timeout=30)
    # 検証
    assert reports == [expected]
    assert set(in_unit) == {True}
    assert len(in_unit) == 8
    assert len(slept) > 4


def test_check_sync_when_sqlite(
    document_store: DocumentStore,
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_notes_db: Callable[..., Path],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """SQLite の行の開けないファイルと上限の超過を警告にする（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, {"rules/a.yaml": "id: a\nname: A\n"})
    make_notes_db(root)
    documents = [
        RULES_TABLE,
        notes_db_table(limit=1),
        notes_db_table(table_id="missing_db", file="data/missing.db"),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=documents))
    # 実行
    result = sync_module.check_sync(document_store, source)
    # 検証
    assert len(result.sqlite_warnings) == 2
    assert result.sqlite_warnings[0].startswith("notes_db: ")
    assert "1" in result.sqlite_warnings[0]
    assert result.sqlite_warnings[1].startswith("missing_db: ")
