from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents.cache_ledger import CacheLedger
from project_index.features.documents.pages import find_page
from project_index.features.documents.parse_database import ParseDatabase
from project_index.features.documents.parse_reader import ParseReader
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.revision_cache import RevisionCache
from project_index.features.documents.revision_pages import find_revision_page
from project_index.features.documents.store import DocumentStore
from project_index.features.history.blob import BlobReader
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.history.types import FileDates
from project_index.features.sources.types import DocumentTable
from project_index.shared.background import BackgroundGate

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.sources.types import ServedSource, SourceConfig


OCT_01 = "2026-10-01T12:00:00+09:00"


RULES_TABLE = DocumentTable(
    id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml"
)


NOTES_TABLE = DocumentTable(
    id="notes",
    paths=["notes/files.yaml", "files.yaml", "other/files.yaml"],
    schema_path="schemas/rule.schema.yaml",
    records="files",
    body_file="path",
)


TERMS_TABLE = DocumentTable(
    id="terms",
    paths=["terms.yaml"],
    schema_path="schemas/rule.schema.yaml",
    records="terms",
)


PAGE_FILES = {
    "rules/a.yaml": "id: a\n",
    "notes/files.yaml": "files:\n  - path: guide.md\n",
    "notes/guide.md": "# Guide\n",
    "terms.yaml": "terms:\n  - id: term-1\n  - id: term-2\n",
}


def _no_dates(_paths: Sequence[str]) -> dict[str, FileDates]:
    """日時を持たない `dates_of`。"""
    return {}


def _cache() -> RevisionCache:
    """解析結果を保存しないリビジョンのキャッシュを作る。"""
    gate = BackgroundGate()
    return RevisionCache(gate, CacheLedger(), ParseReader(ParseStore(ParseDatabase(None)), gate))


def _source(
    root: Path,
    tables: list[DocumentTable],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """`tables` の行を持ち、`default_ref` が `develop` の Git の配信元を返す。"""
    return make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        config=make_source_config(documents=tables, default_ref="develop"),
    )


@pytest.mark.parametrize(
    ("page", "doc_id"),
    [
        pytest.param("rules/a", None, id="page_path"),
        pytest.param("rules/a.yaml", None, id="file_path"),
        pytest.param("notes/guide.md", None, id="body_path"),
        pytest.param("terms.yaml", "term-2", id="doc_id"),
        pytest.param("terms/term-1", None, id="records_page"),
    ],
)
def test_find_revision_page(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    page: str,
    doc_id: str | None,
) -> None:
    """文書のページの特定と同じ文書を返却する（正常系）。"""
    # 準備
    root = git_repo(PAGE_FILES)
    head = run_git(root, "rev-parse", "HEAD").strip()
    tables = [RULES_TABLE, NOTES_TABLE, TERMS_TABLE]
    source = _source(root, tables, make_source_config, make_served_source)
    target = make_target(source, ref="develop", commit=head)
    loaded = DocumentStore(SnapshotStore(tmp_path / "snapshots")).load(target)
    expected = find_page(loaded.documents, page, doc_id=doc_id)
    cache = _cache()
    # 実行
    found = find_revision_page(cache, source, head, tables, _no_dates, page, doc_id=doc_id)
    # 検証
    assert expected is not None
    assert found is not None
    assert (found.path, found.id, found.data) == (expected.path, expected.id, expected.data)


def test_find_revision_page_when_reads_candidates_only(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """候補のファイルのみを読み込む（正常系）。"""
    # 準備
    root = git_repo(
        {"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n", "rules/c.yaml": "id: c\n"}
    )
    head = run_git(root, "rev-parse", "HEAD").strip()
    blob_a = run_git(root, "rev-parse", f"{head}:rules/a.yaml").strip()
    source = _source(root, [RULES_TABLE], make_source_config, make_served_source)
    read_blobs: list[str] = []
    real = BlobReader.read_bytes

    def recording(self: BlobReader, blob: str) -> bytes | None:
        read_blobs.append(blob)
        return real(self, blob)

    monkeypatch.setattr(BlobReader, "read_bytes", recording)
    cache = _cache()
    # 実行
    found = find_revision_page(cache, source, head, [RULES_TABLE], _no_dates, "rules/a")
    # 検証
    assert found is not None
    assert found.path == "rules/a.yaml"
    assert read_blobs == [blob_a]


def test_find_revision_page_when_missing(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """候補のファイルに無い（正常系）。"""
    # 準備
    root = git_repo(PAGE_FILES)
    head = run_git(root, "rev-parse", "HEAD").strip()
    tables = [RULES_TABLE, NOTES_TABLE, TERMS_TABLE]
    source = _source(root, tables, make_source_config, make_served_source)
    cache = _cache()
    # 実行
    found = find_revision_page(cache, source, head, tables, _no_dates, "no/such")
    # 検証
    assert found is None


def test_find_revision_page_when_dates_of_candidates(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """候補のファイルのみの日時を求める（正常系）。"""
    # 準備
    root = git_repo(
        {"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n", "rules/c.yaml": "id: c\n"}
    )
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _source(root, [RULES_TABLE], make_source_config, make_served_source)
    moment = datetime.fromisoformat(OCT_01)
    received: list[list[str]] = []

    def dates_of(paths: Sequence[str]) -> dict[str, FileDates]:
        received.append(list(paths))
        return {"rules/a.yaml": FileDates(created=moment, updated=moment)}

    cache = _cache()
    # 実行
    found = find_revision_page(cache, source, head, [RULES_TABLE], dates_of, "rules/a")
    # 検証
    assert received == [["rules/a.yaml"]]
    assert found is not None
    assert found.updated == moment


def test_find_revision_page_when_body_index(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上のフォルダの管理用の YAML のうち、本文に page のファイル名を含むファイルのみを読み込む（正常系）。"""
    # 準備
    root = git_repo(
        {
            "notes/files.yaml": "files:\n  - path: guide.md\n",
            "notes/guide.md": "# Guide\n",
            "files.yaml": "files:\n  - path: top.md\n",
            "top.md": "# Top\n",
            "other/files.yaml": "files:\n  - path: ../notes/guide.md\n",
        }
    )
    head = run_git(root, "rev-parse", "HEAD").strip()
    blob_top = run_git(root, "rev-parse", f"{head}:top.md").strip()
    blob_other = run_git(root, "rev-parse", f"{head}:other/files.yaml").strip()
    source = _source(root, [NOTES_TABLE], make_source_config, make_served_source)
    read_blobs: list[str] = []
    real = BlobReader.read_bytes

    def recording(self: BlobReader, blob: str) -> bytes | None:
        read_blobs.append(blob)
        return real(self, blob)

    monkeypatch.setattr(BlobReader, "read_bytes", recording)
    cache = _cache()
    # 実行
    found = find_revision_page(cache, source, head, [NOTES_TABLE], _no_dates, "notes/guide.md")
    # 検証
    assert found is not None
    assert (found.path, found.body_path) == ("notes/files.yaml", "notes/guide.md")
    assert blob_top not in read_blobs
    assert blob_other not in read_blobs


def test_find_revision_page_when_logged(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """新たに読み込んだ文書を記録する（正常系）。"""
    # 準備
    root = git_repo(
        {"rules/a.yaml": "id: a\n", "rules/b.yaml": "id: b\n", "rules/c.yaml": "id: c\n"}
    )
    head = run_git(root, "rev-parse", "HEAD").strip()
    source = _source(root, [RULES_TABLE], make_source_config, make_served_source)
    cache = _cache()
    caplog.set_level(logging.INFO)
    # 実行
    find_revision_page(cache, source, head, [RULES_TABLE], _no_dates, "rules/a")
    find_revision_page(cache, source, head, [RULES_TABLE], _no_dates, "rules/a")
    # 検証
    logs = [r.getMessage() for r in caplog.records if "文書を読み込んだ" in r.getMessage()]
    assert len(logs) == 1
    assert "place=revision" in logs[0]
    assert "parsed=1 stored=0 shared=0" in logs[0]
