from __future__ import annotations

import functools
from typing import TYPE_CHECKING, cast

from project_index.features.read.files import get_file
from project_index.server.routes import read as read_route
from tests.integration.server.conftest import SourceSpec
from tests.integration.server.test_list_documents import main_files

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx2
    import pytest

    from tests.integration.server.conftest import ServerEnv

FILE_HEADERS = {"x-content-type-options": "nosniff", "content-security-policy": "sandbox"}


def _docs_files(extra: dict[str, str]) -> dict[str, str]:
    """配信元のフォルダ `docs` の下に main_files と `extra` を置き、リポジトリの直下に `outside.txt` を置くファイル一式を返す。"""
    files = {f"docs/{name}": text for name, text in {**main_files(), **extra}.items()}
    return {**files, "outside.txt": "リポジトリの直下の秘密\n"}


def _sample_in_docs(repo: Path) -> SourceSpec:
    """リポジトリの下のフォルダ `docs` を配信元のフォルダにした Git の配信元 sample を返す。"""
    folder = repo / "docs"
    return SourceSpec(
        id="sample",
        folder=folder,
        config=[folder / "project-index.yaml"],
        scope_read=[folder],
    )


def _headers(response: httpx2.Response) -> dict[str, str | None]:
    """応答のうち、ファイルの中身の取得が付ける 2 つのヘッダーを返却する。"""
    return {
        "x-content-type-options": response.headers.get("x-content-type-options"),
        "content-security-policy": response.headers.get("content-security-policy"),
    }


def test_normal(
    git_repo: Callable[..., Path],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """リビジョンを省いて、default_ref のファイルのバイト列を返却する（正常系）。"""
    # 準備
    repo = git_repo(_docs_files({"assets/guide/figure.png": "PNG-MAIN"}), branch="main")
    before = run_git(repo, "status", "--porcelain")
    env = make_server(_sample_in_docs(repo))
    # 実行
    response = env.client.get("/sources/sample/files/assets/guide/figure.png")
    # 検証
    assert response.status_code == 200
    assert response.content == b"PNG-MAIN"
    assert response.headers["content-type"] == "image/png"
    assert _headers(response) == FILE_HEADERS
    assert run_git(repo, "status", "--porcelain") == before
    assert run_git(repo, "branch", "--show-current").strip() == "main"


def test_normal_when_ref_given(
    git_repo: Callable[..., Path],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """`ref` の commit のファイルのバイト列を返却する（正常系）。"""
    # 準備
    repo = git_repo(_docs_files({"assets/guide/figure.png": "PNG-OLD"}), branch="main")
    parent = run_git(repo, "rev-parse", "HEAD").strip()
    commit_all(repo, {"docs/assets/guide/figure.png": "PNG-NEW"}, "docs: 画像を変える")
    env = make_server(_sample_in_docs(repo))
    # 実行
    old = env.client.get("/sources/sample/files/assets/guide/figure.png", params={"ref": parent})
    new = env.client.get("/sources/sample/files/assets/guide/figure.png")
    # 検証
    assert old.status_code == 200
    assert old.content == b"PNG-OLD"
    assert new.content == b"PNG-NEW"


def test_normal_when_content_type_by_extension(
    git_repo: Callable[..., Path], make_server: Callable[..., ServerEnv]
) -> None:
    """拡張子の対応表に無いファイルは `application/octet-stream`、スクリプトを持つ SVG も `image/svg+xml` で返却する（正常系）。"""
    # 準備
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>\n'
    files = {
        "assets/guide/notes.zzz": "メモ\n",
        "assets/guide/LICENSE": "MIT\n",
        "assets/guide/page.svg": svg,
    }
    repo = git_repo(_docs_files(files), branch="main")
    env = make_server(_sample_in_docs(repo))
    # 実行
    notes = env.client.get("/sources/sample/files/assets/guide/notes.zzz")
    license_file = env.client.get("/sources/sample/files/assets/guide/LICENSE")
    page = env.client.get("/sources/sample/files/assets/guide/page.svg")
    # 検証
    assert (notes.status_code, notes.headers["content-type"]) == (200, "application/octet-stream")
    assert notes.content == "メモ\n".encode()
    assert (license_file.status_code, license_file.headers["content-type"]) == (
        200,
        "application/octet-stream",
    )
    assert license_file.content == b"MIT\n"
    assert (page.status_code, page.headers["content-type"]) == (200, "image/svg+xml")
    assert page.content == svg.encode()
    assert _headers(notes) == FILE_HEADERS
    assert _headers(license_file) == FILE_HEADERS
    assert _headers(page) == FILE_HEADERS


def test_normal_when_disk_storage(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """disk の配信元は `ref` を無視して登録したフォルダのファイルを返却する（正常系）。"""
    # 準備（master には figure.local.png が無く、登録したフォルダにだけ置く）
    company = make_source("company", main_files(), branch="main", storage="disk")
    run_git(company.folder, "branch", "master")
    write_files(company.folder, {"assets/figure.local.png": "PNG-LOCAL"})
    env = make_server(company)
    # 実行
    response = env.client.get(
        "/sources/company/files/assets/figure.local.png", params={"ref": "master"}
    )
    # 検証
    assert response.status_code == 200
    assert response.content == b"PNG-LOCAL"
    assert response.headers["content-type"] == "image/png"


def test_error_when_not_found(
    git_repo: Callable[..., Path],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """無い配信元・配信していない配信元・解決できないリビジョン・無いファイル・範囲の外部を指すパスを断る（異常系）。"""
    # 準備
    repo = git_repo(_docs_files({"assets/guide/figure.png": "PNG-MAIN"}), branch="main")
    broken_config = "name: broken\ndocuments:\n  - id: sample\n"
    broken = make_source("broken", sample_file_set(**{"project-index.yaml": broken_config}))
    env = make_server(_sample_in_docs(repo), broken)
    # 実行
    unknown = env.client.get("/sources/unknown/files/a.png")
    not_served = env.client.get("/sources/broken/files/a.png")
    no_ref = env.client.get(
        "/sources/sample/files/assets/guide/figure.png", params={"ref": "no-such-branch"}
    )
    no_file = env.client.get("/sources/sample/files/no/such.png")
    folder = env.client.get("/sources/sample/files/assets/guide")
    parent_slash = env.client.get("/sources/sample/files/assets/..%2F..%2Foutside.txt")
    parent_dots = env.client.get("/sources/sample/files/assets/%2E%2E/%2E%2E/outside.txt")
    git_dir = env.client.get("/sources/sample/files/.git/config")
    # 検証
    assert (unknown.status_code, unknown.json()["missing"]) == (404, "source")
    assert (not_served.status_code, not_served.json()["missing"]) == (404, "not_served")
    assert not_served.json()["errors"]
    assert (no_ref.status_code, no_ref.json()["missing"]) == (404, "ref")
    assert (no_file.status_code, no_file.json()["missing"]) == (404, "file")
    assert (folder.status_code, folder.json()["missing"]) == (404, "file")
    assert (parent_slash.status_code, parent_slash.json()["missing"]) == (404, "file")
    assert (parent_dots.status_code, parent_dots.json()["missing"]) == (404, "file")
    assert (git_dir.status_code, git_dir.json()["missing"]) == (404, "file")
    assert parent_slash.headers["content-type"] == "application/problem+json"
    assert "秘密" not in parent_slash.text + parent_dots.text


def test_error_when_symlink(
    git_repo: Callable[..., Path],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    tmp_path: Path,
) -> None:
    """シンボリックリンクとシンボリックリンクを経由したパスを、リンク先によらず断る（異常系）。"""
    # 準備（sample はリンクを commit し、company は登録したフォルダにリンクを置く）
    repo = git_repo(_docs_files({"assets/guide/figure.png": "PNG-MAIN"}), branch="main")
    (repo / "docs" / "assets" / "guide" / "link.png").symlink_to("../../../outside.txt")
    (repo / "docs" / "assets" / "guide" / "inner.png").symlink_to("figure.png")
    (repo / "docs" / "assets" / "linkdir").symlink_to("guide")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", "links")
    secret = tmp_path / "secret.txt"
    secret.write_text("disk の秘密\n", encoding="utf-8")
    company = make_source("company", main_files(), branch="main", storage="disk")
    (company.folder / "assets").mkdir()
    (company.folder / "assets" / "key.local.png").symlink_to(secret)
    env = make_server(_sample_in_docs(repo), company)
    # 実行
    link = env.client.get("/sources/sample/files/assets/guide/link.png")
    inner = env.client.get("/sources/sample/files/assets/guide/inner.png")
    through = env.client.get("/sources/sample/files/assets/linkdir/figure.png")
    key = env.client.get("/sources/company/files/assets/key.local.png")
    # 検証
    assert (link.status_code, link.json()["missing"]) == (404, "file")
    assert (inner.status_code, inner.json()["missing"]) == (404, "file")
    assert (through.status_code, through.json()["missing"]) == (404, "file")
    assert (key.status_code, key.json()["missing"]) == (404, "file")
    bodies = link.text + inner.text + through.text + key.text
    assert "秘密" not in bodies
    assert "outside.txt" not in bodies
    assert "PNG-MAIN" not in bodies


def test_error_when_too_large(
    git_repo: Callable[..., Path],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """大きさの上限を超えるファイルを、中身を読み込まずに断る（異常系）。"""
    # 準備（大きさの上限を 1024 バイトに差し替える）
    files = {"assets/guide/large.png": "x" * 2048, "assets/guide/figure.png": "PNG-MAIN"}
    repo = git_repo(_docs_files(files), branch="main")
    monkeypatch.setattr(read_route, "get_file", functools.partial(get_file, max_bytes=1024))
    env = make_server(_sample_in_docs(repo))
    # 実行
    large = env.client.get("/sources/sample/files/assets/guide/large.png")
    figure = env.client.get("/sources/sample/files/assets/guide/figure.png")
    # 検証
    body = cast("dict[str, object]", large.json())
    assert large.status_code == 422
    assert large.headers["content-type"] == "application/problem+json"
    assert body["title"] == "FileTooLargeError"
    assert (body["limitBytes"], body["sizeBytes"]) == (1024, 2048)
    detail = str(body["detail"])
    assert "assets/guide/large.png" in detail
    assert "1024" in detail
    assert "xxxx" not in large.text
    assert (figure.status_code, figure.content) == (200, b"PNG-MAIN")
