from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

from project_index.features.documents import file_contents as file_contents_module
from project_index.features.documents.file_contents import WorktreeContents, decode_text
from project_index.shared.hashing import blob_sha

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest


def _recording(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """`WorktreeContents` のメソッドを包んで呼ばれたパスを記録し、その並びを返す。"""
    calls: list[str] = []
    real = cast("Callable[[WorktreeContents, str], bytes | None]", getattr(WorktreeContents, name))

    def recording(self: WorktreeContents, path: str) -> bytes | None:
        calls.append(path)
        return real(self, path)

    monkeypatch.setattr(WorktreeContents, name, recording)
    return calls


def test_worktree_contents_sha(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """変更の無いファイルは読み込まずに SHA を求める（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a\n", "b.yaml": "b\n", "c.yaml": "c\n", ".gitignore": "ignored/\n"})
    (root / "link.yaml").symlink_to("a.yaml")
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "link")
    run_git(root, "update-index", "--assume-unchanged", "c.yaml")
    write_files(
        root,
        {"b.yaml": "b2\n", "c.yaml": "c2\n", "new.yaml": "new\n", "ignored/x.yaml": "ignored\n"},
    )
    paths = ["a.yaml", "b.yaml", "c.yaml", "new.yaml", "ignored/x.yaml", "link.yaml"]
    expected = run_git(root, "hash-object", "--", *paths).split()
    reads = _recording(monkeypatch, "read")
    contents = WorktreeContents(root, use_index=True)
    # 実行
    result = [contents.sha(path) for path in paths]
    # 検証
    assert result == expected
    assert reads == ["b.yaml", "c.yaml", "new.yaml", "ignored/x.yaml", "link.yaml"]


def test_worktree_contents_sha_when_not_repo(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """Git の管理外のフォルダ（正常系）。"""
    # 準備
    write_files(tmp_path, {"a.yaml": "a\n"})
    contents = WorktreeContents(tmp_path, use_index=True)
    # 実行
    result = contents.sha("a.yaml")
    # 検証
    assert result == blob_sha(b"a\n")


def test_worktree_contents_body_sha_when_changed_after_index(
    git_repo: Callable[..., Path],
) -> None:
    """索引の SHA を取得した後の書き換えを反映する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a\n", "body.md": "old\n"})
    contents = WorktreeContents(root, use_index=True)
    contents.sha("a.yaml")
    (root / "body.md").write_text("new\n", encoding="utf-8")
    stat = (root / "body.md").stat()
    # 実行
    result = contents.body_sha("body.md")
    # 検証
    assert result == blob_sha(b"new\n")
    assert contents.body_stamp("body.md") == (stat.st_mtime_ns, stat.st_size)


def test_worktree_contents_body_sha_when_not_changed(
    git_repo: Callable[..., Path], run_git: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """変わっていない本文のファイルは索引の SHA を使用する（正常系）。"""
    # 準備
    root = git_repo({"body.md": "text\n"})
    expected = run_git(root, "hash-object", "body.md").strip()
    later = time.time_ns() + file_contents_module.CHANGE_MARGIN_NS * 2
    monkeypatch.setattr(file_contents_module.time, "time_ns", lambda: later)
    contents = WorktreeContents(root, use_index=True)
    reads = _recording(monkeypatch, "read_body")
    # 実行
    result = contents.body_sha("body.md")
    # 検証
    assert result == expected
    assert reads == []


def test_worktree_contents_read_body_when_outside(tmp_path: Path) -> None:
    """配信元の外を指すリンクを読まない（正常系）。"""
    # 準備
    (tmp_path / "outside.md").write_text("外\n", encoding="utf-8")
    root = tmp_path / "source"
    root.mkdir()
    (root / "link.md").symlink_to(tmp_path / "outside.md")
    contents = WorktreeContents(root, use_index=False)
    # 実行
    result = contents.read_body("link.md")
    # 検証
    assert result is None


def test_decode_text() -> None:
    """改行を統一する（正常系）。"""
    # 実行
    result = decode_text(b"a\r\nb\rc\n")
    # 検証
    assert result == "a\nb\nc\n"
