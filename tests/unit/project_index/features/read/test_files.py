from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.read.files import get_file, media_type_of, split_path
from project_index.shared.errors import FileTooLargeError, SourceFileNotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.sources.types import ServedSource, SourceConfig


@pytest.fixture
def file_store(tmp_path: Path) -> DocumentStore:
    """リビジョンの書き出しを `tmp_path` に置く文書のストアを返す。"""
    return DocumentStore(SnapshotStore(tmp_path / "snapshots"))


@pytest.fixture
def git_file_target(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """配信元のフォルダがリポジトリの下の `docs` の Git の配信元で、HEAD の commit を指す読み取りの場所を作る関数を返す。

    `links` は `docs` からのリンクのパス → リンク先の文字列で、ファイルと一緒に commit する。
    """

    def _make(files: dict[str, str], links: dict[str, str] | None = None) -> Target:
        repo = git_repo(files)
        for link, destination in (links or {}).items():
            path = repo / "docs" / link
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(destination)
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-m", "links", "--allow-empty")
        commit = run_git(repo, "rev-parse", "HEAD").strip()
        source = make_served_source(
            id="sample",
            root=repo / "docs",
            is_git=True,
            repo_root=repo,
            config=make_source_config(documents=[], default_ref="develop"),
        )
        return make_target(source, ref="develop", commit=commit, access="read")

    return _make


@pytest.fixture
def disk_file_target(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """commit を持たない（disk・Git の管理外の）配信元の読み取りの場所を作る関数を返す。

    `links` は配信元のフォルダからのリンクのパス → リンク先の絶対パスで、ファイルと一緒に作る。
    """

    def _make(files: dict[str, str], links: dict[str, Path] | None = None) -> Target:
        root = tmp_path / "disk"
        write_files(root, files)
        for link, destination in (links or {}).items():
            path = root / link
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(destination)
        source = make_served_source(
            id="company", root=root, config=make_source_config(documents=[])
        )
        return make_target(source, access="read")

    return _make


class _NoBlobStore:
    """blob の読み取りを呼ばれたら失敗する文書のストアの偽物。"""

    def blob_reader(self, target: Target) -> object:
        """呼ばれたら失敗する。"""
        message = f"blob を読んではいけない: {target.source.id}"
        raise AssertionError(message)


def test_get_file(git_file_target: Callable[..., Target], file_store: DocumentStore) -> None:
    """Git の配信元の commit のファイルを返却する（正常系）。"""
    # 準備
    target = git_file_target({"docs/assets/a.png": "PNG-1", "outside.txt": "secret"})
    # 実行
    result = get_file(target, "assets/a.png", store=file_store)
    # 検証
    assert result.content == b"PNG-1"
    assert result.media_type == "image/png"


def test_get_file_when_disk(
    disk_file_target: Callable[..., Target], file_store: DocumentStore
) -> None:
    """commit を持たない読み取りの場所は登録したフォルダのファイルを返却する（正常系）。"""
    # 準備
    target = disk_file_target({"assets/b.png": "PNG-B"})
    # 実行
    result = get_file(target, "assets/b.png", store=file_store)
    # 検証
    assert result.content == b"PNG-B"
    assert result.media_type == "image/png"


def test_get_file_when_symlink(
    git_file_target: Callable[..., Target],
    disk_file_target: Callable[..., Target],
    file_store: DocumentStore,
    tmp_path: Path,
) -> None:
    """シンボリックリンクを断る（異常系）。"""
    # 準備
    git_target = git_file_target(
        {"docs/assets/guide/a.png": "PNG-1", "outside.txt": "secret"},
        links={"assets/link.png": "../../outside.txt", "assets/dir": "guide"},
    )
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    (tmp_path / "secret_dir").mkdir()
    (tmp_path / "secret_dir" / "a.png").write_text("secret", encoding="utf-8")
    disk_target = disk_file_target(
        {"assets/c.png": "PNG-C"},
        links={"assets/key.png": tmp_path / "secret.txt", "assets/dir": tmp_path / "secret_dir"},
    )
    # 実行・検証
    with pytest.raises(SourceFileNotFoundError, match=re.escape("assets/link.png")):
        get_file(git_target, "assets/link.png", store=file_store)
    with pytest.raises(SourceFileNotFoundError, match=re.escape("assets/dir/a.png")):
        get_file(git_target, "assets/dir/a.png", store=file_store)
    with pytest.raises(SourceFileNotFoundError, match=re.escape("assets/key.png")):
        get_file(disk_target, "assets/key.png", store=file_store)
    with pytest.raises(SourceFileNotFoundError, match=re.escape("assets/dir/a.png")):
        get_file(disk_target, "assets/dir/a.png", store=file_store)


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("no/such.png", id="missing"),
        pytest.param("assets", id="folder"),
        pytest.param("../outside.txt", id="parent"),
        pytest.param(".git/config", id="git"),
    ],
)
def test_get_file_when_not_found(
    git_file_target: Callable[..., Target],
    disk_file_target: Callable[..., Target],
    file_store: DocumentStore,
    path: str,
) -> None:
    """無いファイル・フォルダ・範囲の外部を断る（異常系）。"""
    # 準備
    git_target = git_file_target({"docs/assets/a.png": "PNG-1", "outside.txt": "secret"})
    disk_target = disk_file_target({"assets/a.png": "PNG-1", ".git/config": "[core]\n"})
    # 実行・検証
    with pytest.raises(SourceFileNotFoundError, match="ファイルがありません"):
        get_file(git_target, path, store=file_store)
    with pytest.raises(SourceFileNotFoundError, match="ファイルがありません"):
        get_file(disk_target, path, store=file_store)


def test_get_file_when_too_large(
    git_file_target: Callable[..., Target], disk_file_target: Callable[..., Target]
) -> None:
    """大きさの上限を超えるファイルを読まずに断る（異常系）。"""
    # 準備
    git_target = git_file_target({"docs/assets/large.png": "x" * 2048})
    disk_target = disk_file_target({"assets/large.png": "x" * 2048})
    store = cast("DocumentStore", _NoBlobStore())
    # 実行
    with pytest.raises(FileTooLargeError) as git_error:
        get_file(git_target, "assets/large.png", store=store, max_bytes=1024)
    with pytest.raises(FileTooLargeError) as disk_error:
        get_file(disk_target, "assets/large.png", store=store, max_bytes=1024)
    # 検証
    assert (git_error.value.limit_bytes, git_error.value.size_bytes) == (1024, 2048)
    assert (disk_error.value.limit_bytes, disk_error.value.size_bytes) == (1024, 2048)
    assert git_error.value.path == "assets/large.png"


def test_split_path() -> None:
    """区切りの並びにする（正常系）。"""
    # 実行
    result = split_path("assets/guide/a.png")
    # 検証
    assert result == ("assets", "guide", "a.png")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("../a", id="parent"),
        pytest.param("a/../../b", id="parent_inside"),
        pytest.param("/etc/passwd", id="absolute"),
        pytest.param("a//b", id="empty_segment"),
        pytest.param("./a", id="current"),
        pytest.param(".git/config", id="git"),
        pytest.param("a/.git/x", id="git_inside"),
        pytest.param("a\\b", id="backslash"),
        pytest.param("", id="empty"),
    ],
)
def test_split_path_when_outside(path: str) -> None:
    """範囲の外部を指すパスを断る（異常系）。"""
    # 実行・検証
    with pytest.raises(SourceFileNotFoundError, match="ファイルがありません"):
        split_path(path)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("a.png", "image/png", id="png"),
        pytest.param("a.svg", "image/svg+xml", id="svg"),
        pytest.param("A.PNG", "image/png", id="upper"),
    ],
)
def test_media_type_of(path: str, expected: str) -> None:
    """拡張子の種類を返却する（正常系）。"""
    # 実行
    result = media_type_of(path)
    # 検証
    assert result == expected


@pytest.mark.parametrize(
    "path",
    [pytest.param("notes.zzz", id="unknown"), pytest.param("LICENSE", id="no_extension")],
)
def test_media_type_of_when_unknown(path: str) -> None:
    """決められない拡張子（正常系）。"""
    # 実行
    result = media_type_of(path)
    # 検証
    assert result == "application/octet-stream"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("a.svgz", "application/gzip", id="svgz"),
        pytest.param("a.tar.gz", "application/gzip", id="tar_gz"),
        pytest.param("a.gz", "application/gzip", id="gz"),
        pytest.param("a.bz2", "application/octet-stream", id="bz2"),
    ],
)
def test_media_type_of_when_encoded(path: str, expected: str) -> None:
    """圧縮したファイルは展開した後の種類を返却しない（正常系）。"""
    # 実行
    result = media_type_of(path)
    # 検証
    assert result == expected
