"""git の子プロセスでの実行。"""

from __future__ import annotations

import errno
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.shared.child_env import child_process_env
from project_index.shared.child_process import stop_process
from project_index.shared.deadline import wait_limit
from project_index.shared.paths import normalize_path
from project_index.shared.timeouts import limit_text, log_long_wait, timeout_limit

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}
STDERR_TAIL_LINES = 5
# git を起動できない `OSError` のうち、一時的な失敗にするエラー番号（端末の資源の不足）
RESOURCE_ERRNOS = (errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE)
# 索引の通常のファイルのモード（シンボリックリンク・サブモジュールは含まない）
_FILE_MODES = ("100644", "100755")


class GitError(Exception):
    """git が 0 以外で終わったか、待ち時間の上限を超えたか、資源の不足で起動できなかったこと。"""

    def __init__(
        self,
        args_: list[str],
        returncode: int,
        stderr: str,
        *,
        timed_out: bool = False,
        limit_sec: float = 0,
        limit_key: str = "",
        resource_shortage: bool = False,
        stdout: str = "",
    ) -> None:
        super().__init__(f"git {' '.join(args_)}: {stderr}")
        self.args_ = args_
        self.returncode = returncode
        self.stderr = stderr
        self.timed_out = timed_out
        # 時間切れのときに適用していた、待ち時間の上限の秒数と設定のキー
        self.limit_sec = limit_sec
        self.limit_key = limit_key
        # 端末の資源の不足で git を起動できなかったか
        self.resource_shortage = resource_shortage
        # 失敗した呼び出しの標準出力（`push --porcelain` の参照の行を読む）
        self.stdout = stdout

    @property
    def temporary(self) -> bool:
        """再試行で解消し得る失敗か（時間切れか資源の不足）。"""
        return self.timed_out or self.resource_shortage


def _tail(text: str) -> str:
    """標準エラーの末尾 `STDERR_TAIL_LINES` 行を返す。"""
    return "\n".join(text.strip().splitlines()[-STDERR_TAIL_LINES:])


def _timeout_error(args: list[str], cwd: Path, seconds: float, key: str) -> GitError:
    """上限で止めたことを警告のログに残し、時間切れの例外を作る（送らない）。"""
    text = limit_text(seconds, key)
    logger.warning("git が待ち時間の上限を超えた（引数: %s・cwd: %s・%s）", args, cwd, text)
    return GitError(
        args,
        -1,
        f"{text} を超えたため止めました",
        timed_out=True,
        limit_sec=seconds,
        limit_key=key,
    )


def _start(command: list[str], cwd: Path) -> subprocess.Popen[bytes]:
    """git を新しいセッションで起動し、端末の資源の不足による失敗を `GitError` にする。"""
    try:
        return subprocess.Popen(  # noqa: S603
            command,
            cwd=cwd,
            env=child_process_env(GIT_ENV),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        # フォルダが無いなど、資源の不足でない失敗はそのまま送る
        if error.errno not in RESOURCE_ERRNOS:
            raise
        args = command[1:]
        logger.warning("git を起動できなかった（引数: %s・cwd: %s・%s）", args, cwd, error)
        raise GitError(
            args, -1, f"起動できませんでした（{error}）", resource_shortage=True
        ) from error


def run_git(
    args: Sequence[str],
    *,
    cwd: Path,
    binary: bool = False,
    timeout: float | None = None,
    limit_key: str = "timeouts.git_sec",
) -> str | bytes:
    """git を子プロセスで 1 回呼び、標準出力を返す。"""
    # 待ち時間の上限は、指定が無ければ git の呼び出しに共通の上限にする
    limit = timeout_limit("git_sec") if timeout is None else (timeout, limit_key)
    # 応答の上限を持つ要求の中では、上限までの残りの時間に収める
    seconds, key = wait_limit(*limit)
    # 残りの時間が無い: 起動しない
    if seconds <= 0:
        raise _timeout_error(list(args), cwd, seconds, key)
    started = time.monotonic()
    process = _start(["git", *args], cwd)
    try:
        stdout_bytes, stderr_bytes = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired as error:
        stop_process(process)
        raise _timeout_error(list(args), cwd, seconds, key) from error
    log_long_wait(f"git {' '.join(args)}", time.monotonic() - started, limit[1], limit[0])
    if process.returncode != 0:
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        raise GitError(list(args), process.returncode, _tail(stderr), stdout=stdout)
    if binary:
        return stdout_bytes
    return stdout_bytes.decode("utf-8")


def repo_root(path: Path) -> Path | None:
    """フォルダが Git の作業ツリーの中なら、その直下を返す。"""
    try:
        output = run_git(["rev-parse", "--show-toplevel"], cwd=path)
    except GitError as error:
        # 一時的な失敗は、Git の管理外と区別する
        if error.temporary:
            raise
        return None
    except FileNotFoundError, NotADirectoryError:
        return None
    text = output if isinstance(output, str) else output.decode("utf-8")
    return normalize_path(text.rstrip("\n"))


def main_repo_root(path: Path) -> Path | None:
    """ワークツリーの中からでも、メインのリポジトリ（クローン本体）の直下を返す。"""
    try:
        output = run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)
    except GitError as error:
        # 一時的な失敗は、Git の管理外と区別する
        if error.temporary:
            raise
        return None
    except FileNotFoundError, NotADirectoryError:
        return None
    text = output if isinstance(output, str) else output.decode("utf-8")
    return normalize_path(str(Path(text.rstrip("\n")).parent))


def is_ignored(path: Path, top: Path) -> bool:
    """ファイルが `.gitignore` などで無視されているかを返す。"""
    try:
        relative = Path(os.path.abspath(path)).relative_to(top).as_posix()
        run_git(["check-ignore", "-q", "--", relative], cwd=top)
    except GitError as error:
        # 一時的な失敗は、無視されていない判定にしない
        if error.temporary:
            raise
        # 無視されていない（終了コード 1）と、失敗（128）は区別しない
        return False
    except ValueError, FileNotFoundError, NotADirectoryError:
        return False
    return True


def ignored_paths(root: Path) -> list[str] | None:
    """フォルダの配下で Git が無視するファイルとフォルダを、`root` からのパスの昇順で返す。

    無視のパターンに当たるフォルダは中のファイルを並べず `/` で終わる 1 行になる。
    Git の作業ツリーでないなど一覧を取れないときは `None` を返す。
    """
    try:
        # `--directory` で無視されたフォルダを 1 行にまとめ、返る行の数をフォルダの単位に抑える
        output = run_git(
            ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
            cwd=root,
        )
    except GitError, FileNotFoundError, NotADirectoryError:
        return None
    text = output if isinstance(output, str) else output.decode("utf-8")
    return sorted(path for path in text.split("\0") if path)


def worktree_heads(repo: Path) -> list[tuple[Path, str]]:
    """`worktree list --porcelain` から、ブランチを指すワークツリーの直下とブランチの名前の組を返す。"""
    output = run_git(["worktree", "list", "--porcelain"], cwd=repo)
    text = output if isinstance(output, str) else output.decode("utf-8")
    heads: list[tuple[Path, str]] = []
    path: Path | None = None
    for line in text.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        # 切り離した HEAD のワークツリーは branch の行を持たないので拾わない
        elif line.startswith("branch refs/heads/") and path is not None:
            heads.append((path, line.removeprefix("branch refs/heads/")))
    return heads


def clean_blobs(root: Path) -> dict[str, str]:
    """フォルダの配下の、索引と内容が同じ追跡済みのファイルの blob の SHA を、`root` からのパスで返却する。

    Git の作業ツリーでないなど一覧を取れないときは空を返却する。
    """
    try:
        listed = run_git(["ls-files", "-s", "-v", "-z"], cwd=root, binary=True)
        changed = run_git(["diff-files", "--name-only", "--relative", "-z"], cwd=root, binary=True)
    except GitError, FileNotFoundError, NotADirectoryError:
        return {}
    blobs: dict[str, str] = {}
    for entry in _records(listed):
        meta, path = entry.split("\t", 1)
        state, mode, sha, _ = meta.split(" ")
        # `H`（通常）のほかは、内容の変更を検知しない指定か競合のため、索引の SHA を使用しない
        if state == "H" and mode in _FILE_MODES:
            blobs[path] = sha
    for path in _records(changed):
        blobs.pop(path, None)
    return blobs


def _records(output: str | bytes) -> list[str]:
    """`-z` の出力を、ファイルシステムと同じ文字列のパスで分ける。"""
    text = output if isinstance(output, str) else os.fsdecode(output)
    return [record for record in text.split("\0") if record]
