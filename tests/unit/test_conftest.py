import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_write_files_when_same_size_and_mtime(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    run_git: Callable[..., str],
) -> None:
    """書き換えの前後で大きさと更新日時が同じでも、git が変更を検出する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "name: old\n"})
    # git が ctime の違いで変更を検出しないようにする
    run_git(root, "config", "core.trustctime", "false")
    target = root / "a.yaml"
    # index の更新日時より前にし、git が内容を比べずに stat のみで判定する状態にする
    os.utime(target, ns=(1_000_000_000, 1_000_000_000))
    run_git(root, "update-index", "--refresh")
    # 実行
    write_files(root, {"a.yaml": "name: new\n"})
    os.utime(target, ns=(1_000_000_000, 1_000_000_000))
    run_git(root, "commit", "-am", "new")
    # 検証
    assert run_git(root, "show", "HEAD:a.yaml") == "name: new\n"


def test_write_files_when_existing(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """書き換えで、権限と親フォルダの更新日時を変えず、ほかのファイルを残さない（正常系）。"""
    # 準備
    target = tmp_path / "docs" / "a.sh"
    write_files(tmp_path, {"docs/a.sh": "old\n"})
    target.chmod(0o755)
    os.utime(target.parent, ns=(1_000_000_000, 1_000_000_000))
    # 実行
    write_files(tmp_path, {"docs/a.sh": "new\n"})
    # 検証
    assert target.read_text(encoding="utf-8") == "new\n"
    assert target.stat().st_mode & 0o777 == 0o755
    assert target.parent.stat().st_mtime_ns == 1_000_000_000
    assert [path.name for path in target.parent.iterdir()] == ["a.sh"]
