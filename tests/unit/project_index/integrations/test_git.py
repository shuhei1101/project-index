from __future__ import annotations

import errno
import os
import subprocess
import time
from typing import TYPE_CHECKING, cast

import pytest

from project_index.integrations.git import (
    GitError,
    clean_blobs,
    ignored_paths,
    is_ignored,
    main_repo_root,
    repo_root,
    run_git,
    worktree_heads,
)
from project_index.shared.deadline import (
    Deadline,
    RequestLimits,
    request_limits,
    start_deadline,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from tests.unit.project_index.conftest import TimeOutGit


def test_run_git(git_repo: Callable[..., Path]) -> None:
    """標準出力を返す（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    # 実行
    result = run_git(["rev-parse", "--is-inside-work-tree"], cwd=root)
    # 検証
    assert result == "true\n"


def test_run_git_when_failed(git_repo: Callable[..., Path]) -> None:
    """失敗を例外にする（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    # 実行・検証
    with pytest.raises(GitError) as exc_info:
        run_git(["rev-parse", "nope"], cwd=root)
    assert exc_info.value.returncode != 0
    assert "nope" in exc_info.value.stderr


@pytest.fixture
def git_editor(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """`git commit` が開くエディターを、指定した秒数止まるコマンドにする関数を返す。"""

    def _set(seconds: int) -> None:
        monkeypatch.setenv("GIT_EDITOR", f"sleep {seconds}; true")
        monkeypatch.setenv("GIT_AUTHOR_NAME", "tester")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "tester@example.com")
        monkeypatch.setenv("GIT_COMMITTER_NAME", "tester")
        monkeypatch.setenv("GIT_COMMITTER_EMAIL", "tester@example.com")

    return _set


def _group_exited(pgid: int) -> bool:
    """プロセスグループの全てのプロセスが終わったかを、10 秒まで待って返す。"""
    until = time.monotonic() + 10
    while time.monotonic() < until:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_run_git_when_timeout(
    git_repo: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    git_editor: Callable[[int], None],
    set_timeouts: Callable[..., None],
) -> None:
    """待ち時間の上限を超える（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    set_timeouts(git_sec=1)
    # 停止されずに残った場合に、終了の待ちの 10 秒より長く動き続ける秒数
    git_editor(30)
    started: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def recording_popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        """起こした子プロセスを記録して返す。"""
        process = cast("Callable[..., subprocess.Popen[bytes]]", real_popen)(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", recording_popen)
    # 実行・検証
    with pytest.raises(GitError, match=r"1 秒・設定のキー timeouts\.git_sec") as exc_info:
        run_git(["commit", "--allow-empty"], cwd=root)
    assert exc_info.value.timed_out is True
    assert exc_info.value.limit_sec == 1
    assert exc_info.value.limit_key == "timeouts.git_sec"
    assert started
    # git と、git が起動したエディターのどちらも残らない
    assert all(_group_exited(process.pid) for process in started)


def test_run_git_when_timeout_given(
    git_repo: Callable[..., Path], git_editor: Callable[[int], None]
) -> None:
    """指定した待ち時間の上限を超える（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    git_editor(1)
    # 実行・検証
    with pytest.raises(
        GitError, match=r"0\.1 秒・設定のキー timeouts\.git_archive_sec を超えたため止めました"
    ) as exc_info:
        run_git(
            ["commit", "--allow-empty"],
            cwd=root,
            timeout=0.1,
            limit_key="timeouts.git_archive_sec",
        )
    assert exc_info.value.timed_out is True


def test_run_git_when_respond_by(
    git_repo: Callable[..., Path], git_editor: Callable[[int], None]
) -> None:
    """応答の上限の前に止め、`index.lock` を残さない（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    git_editor(10)
    started = time.monotonic()
    limits = RequestLimits(
        source_load=start_deadline("source_load_sec"),
        respond_by=Deadline(limit_sec=4, started=started, key="timeouts.docs_mcp_response_sec"),
    )
    # 実行・検証
    with (
        request_limits(limits),
        pytest.raises(GitError, match=r"timeouts\.docs_mcp_response_sec") as exc_info,
    ):
        run_git(["commit", "--allow-empty"], cwd=root)
    assert time.monotonic() - started < 4
    assert exc_info.value.timed_out is True
    assert not (root / ".git" / "index.lock").exists()


def test_repo_root(git_repo: Callable[..., Path]) -> None:
    """リポジトリの中のフォルダ（正常系）。"""
    # 準備
    root = git_repo({"docs/a.yaml": "a: 1\n"})
    # 実行
    result = repo_root(root / "docs")
    # 検証
    assert result == root


def test_repo_root_when_not_git(tmp_path: Path) -> None:
    """Git の管理外（正常系）。"""
    # 実行
    result = repo_root(tmp_path)
    # 検証
    assert result is None


def test_main_repo_root(git_repo: Callable[..., Path], run_git: Callable[..., str]) -> None:
    """クローン本体とワークツリー（正常系）。"""
    from project_index.integrations.git import main_repo_root

    # 準備
    root = git_repo({"docs/a.yaml": "a: 1\n"})
    worktree = root / ".claude" / "worktrees" / "x"
    run_git(root, "worktree", "add", "-b", "feat/x", str(worktree))
    # 実行
    results = [main_repo_root(root), main_repo_root(worktree / "docs")]
    # 検証
    assert results == [root.resolve(), root.resolve()]


def test_main_repo_root_when_not_git(tmp_path: Path) -> None:
    """Git の管理外（正常系）。"""
    from project_index.integrations.git import main_repo_root

    # 実行
    result = main_repo_root(tmp_path)
    # 検証
    assert result is None


def test_is_ignored(git_repo: Callable[..., Path]) -> None:
    """無視されている（正常系）。"""
    # 準備
    root = git_repo({".gitignore": "project-index.local.yaml\n"})
    (root / "project-index.local.yaml").write_text("name: x\n", encoding="utf-8")
    # 実行
    result = is_ignored(root / "project-index.local.yaml", root)
    # 検証
    assert result is True


def test_is_ignored_when_not_ignored(git_repo: Callable[..., Path]) -> None:
    """無視されていない（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    (root / "project-index.yaml").write_text("name: x\n", encoding="utf-8")
    # 実行
    result = is_ignored(root / "project-index.yaml", root)
    # 検証
    assert result is False


def test_ignored_paths(
    git_repo: Callable[..., Path], write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """無視されたファイルとフォルダ（正常系）。"""
    # 準備
    root = git_repo({".gitignore": "dist/\n*.log\n"})
    write_files(root, {"dist/app.js": "a\n", "dist/sub/b.js": "b\n", "a.log": "l\n", "b.md": "m\n"})
    # 実行
    result = ignored_paths(root)
    # 検証
    assert result == ["a.log", "dist/"]


def test_ignored_paths_when_subfolder(
    git_repo: Callable[..., Path], write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """サブフォルダからのパス（正常系）。"""
    # 準備
    root = git_repo({".gitignore": "dist/\n*.log\n", "docs/keep.md": "k\n"})
    write_files(root, {"docs/x.log": "x\n"})
    # 実行
    result = ignored_paths(root / "docs")
    # 検証
    assert result == ["x.log"]


def test_ignored_paths_when_not_repo(tmp_path: Path) -> None:
    """Git の作業ツリーでない（正常系）。"""
    # 準備
    folder = tmp_path / "plain"
    folder.mkdir()
    # 実行
    result = ignored_paths(folder)
    # 検証
    assert result is None


def test_worktree_heads(git_repo: Callable[..., Path], run_git: Callable[..., str]) -> None:
    """クローン本体とワークツリーと切り離した HEAD（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    feature = root.parent / "wt-feature"
    detached = root.parent / "wt-detached"
    run_git(root, "worktree", "add", "-b", "feat/x", str(feature))
    run_git(root, "worktree", "add", "--detach", str(detached))
    # 実行
    result = worktree_heads(root)
    # 検証
    assert [(path.resolve(), branch) for path, branch in result] == [
        (root.resolve(), "develop"),
        (feature.resolve(), "feat/x"),
    ]


def test_clean_blobs(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """変更したファイルと指定のあるファイルを含めない（正常系）。"""
    # 準備
    root = git_repo({"same.yaml": "a\n", "changed.yaml": "b\n", "skipped.yaml": "c\n"})
    (root / "link.yaml").symlink_to("same.yaml")
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", "link")
    run_git(root, "update-index", "--skip-worktree", "skipped.yaml")
    write_files(root, {"changed.yaml": "b2\n", "untracked.yaml": "d\n"})
    expected = run_git(root, "hash-object", "same.yaml").strip()
    # 実行
    result = clean_blobs(root)
    # 検証
    assert result == {"same.yaml": expected}


def test_clean_blobs_when_restored_mtime(
    git_repo: Callable[..., Path], write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """大きさと更新日時を戻した書き換えを含めない（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "aaa\n", "b.yaml": "bbb\n"})
    path = root / "a.yaml"
    before = path.stat()
    write_files(root, {"a.yaml": "zzz\n"})
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    # 実行
    result = clean_blobs(root)
    # 検証
    assert set(result) == {"b.yaml"}


def test_clean_blobs_when_not_repo(tmp_path: Path) -> None:
    """Git の作業ツリーでない（正常系）。"""
    # 実行
    result = clean_blobs(tmp_path)
    # 検証
    assert result == {}


@pytest.mark.parametrize(
    "number",
    [
        pytest.param(errno.EAGAIN, id="eagain"),
        pytest.param(errno.ENOMEM, id="enomem"),
        pytest.param(errno.EMFILE, id="emfile"),
        pytest.param(errno.ENFILE, id="enfile"),
    ],
)
def test_run_git_when_resource_shortage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    """端末の資源の不足を一時的な失敗にする（異常系）。"""

    # 準備
    def failing_popen(*_args: object, **_kwargs: object) -> object:
        raise OSError(number, "資源の不足")

    monkeypatch.setattr(subprocess, "Popen", failing_popen)
    # 実行・検証
    with pytest.raises(GitError, match="起動できませんでした") as exc_info:
        run_git(["status"], cwd=tmp_path)
    assert exc_info.value.returncode == -1
    assert exc_info.value.resource_shortage is True
    assert exc_info.value.temporary is True


def _every_call(_args: Sequence[str], _cwd: Path) -> bool:
    """全ての git の呼び出しに該当する。"""
    return True


def test_repo_root_when_temporary(git_repo: Callable[..., Path], time_out_git: TimeOutGit) -> None:
    """時間切れを Git の管理外にしない（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    time_out_git(_every_call)
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        repo_root(root)


def test_main_repo_root_when_temporary(
    git_repo: Callable[..., Path], time_out_git: TimeOutGit
) -> None:
    """時間切れを Git の管理外にしない（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    time_out_git(_every_call)
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        main_repo_root(root)


def test_is_ignored_when_temporary(git_repo: Callable[..., Path], time_out_git: TimeOutGit) -> None:
    """時間切れを無視されていない判定にしない（異常系）。"""
    # 準備
    root = git_repo({"project-index.yaml": "name: sample\n"})
    time_out_git(_every_call)
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        is_ignored(root / "project-index.yaml", root)
