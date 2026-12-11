"""直コミットのブランチとワークツリーの解決と、コミットする前の作業ツリーの確認。"""

from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.access.workplace import (
    base_of,
    find_worktree,
)
from project_index.integrations.git import run_git, worktree_heads
from project_index.shared.commit_errors import (
    BranchNotAllowedError,
    CommitWorktreeNotFoundError,
    DirectCommitNotConfiguredError,
    UncommittedChangesError,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from project_index.features.sources.types import ServedSource
    from project_index.features.write.types import CommitSpec


# `status --porcelain=v1` の 1 行のうち、パスの前の状態の 2 文字と空白の長さ
STATUS_PREFIX_LEN = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class CommitPlan:
    """1 回の直コミットの配信元・ブランチ・ワークツリー・リポジトリ・説明。"""

    source_id: str
    branch: str
    # ブランチを HEAD が指すワークツリーの直下
    worktree: Path
    # `git rev-parse --git-common-dir` の絶対パス。排他の単位
    repo: Path
    message: str
    # ワークツリーの中の配信元のフォルダ。生成物とみなすパスの範囲
    base: Path


@dataclass(frozen=True, slots=True, kw_only=True)
class DirtyFiles:
    """書き込みの前にワークツリーにあった未コミットの変更のパスと内容のハッシュ。"""

    # ワークツリーの直下からのパス → 内容のハッシュ（削除されたファイルは `None`）
    hashes: dict[str, str | None]


def resolve_commit_plan(source: ServedSource, commit: CommitSpec) -> CommitPlan:
    """配信元の直コミットの設定と `commit` から、ブランチとそのワークツリーを決める。"""
    settings = source.config.direct_commit
    # 直コミットを使用できない配信元は断る
    reason = _not_configured_reason(source)
    if reason is not None or settings is None or source.repo_root is None:
        raise DirectCommitNotConfiguredError(
            message=f"{source.id} は直コミットを使用できません: {reason or '直コミットの設定が無い'}",
            source_id=source.id,
            reason=reason or "直コミットの設定が無い",
            next_steps=["配信元の設定の direct_commit と、端末の設定の storage を確認してください"],
        )
    branch = commit.branch or settings.branch
    # 既定のブランチでも上書きできるブランチでもなければ断る
    if branch != settings.branch and not any(
        fnmatch.fnmatchcase(branch, pattern) for pattern in settings.branches
    ):
        raise BranchNotAllowedError(
            message=(
                f"{branch} は {source.id} の直コミットで上書きできないブランチです"
                f"（上書きできるブランチ: {', '.join([settings.branch, *settings.branches])}）"
            ),
            branch=branch,
            allowed=[settings.branch, *settings.branches],
            next_steps=[
                "commit.branch を省くか、direct_commit.branches のブランチを指定してください"
            ],
        )
    worktree = _branch_worktree(source, source.repo_root, branch)
    repo = Path(
        git_text(
            run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=worktree)
        ).strip()
    )
    return CommitPlan(
        source_id=source.id,
        branch=branch,
        worktree=worktree,
        repo=repo,
        message=commit.message,
        base=base_of(source, worktree),
    )


def snapshot_dirty(plan: CommitPlan) -> DirtyFiles:
    """書き込みの前のワークツリーの未コミットの変更のパスと内容のハッシュを控える。"""
    output = git_text(
        run_git(
            ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
            cwd=plan.worktree,
        )
    )
    hashes: dict[str, str | None] = {}
    # 1 行は `XY パス`。-z なのでパスはそのままの文字で NUL で区切られる
    for entry in output.split("\0"):
        # 状態の 2 文字と空白の後にパスが続く。空の区切りは飛ばす
        if len(entry) <= STATUS_PREFIX_LEN:
            continue
        path = entry[STATUS_PREFIX_LEN:]
        hashes[path] = _file_hash(plan.worktree / path)
    return DirtyFiles(hashes=hashes)


def check_clean(dirty: DirtyFiles, paths: Iterable[str]) -> None:
    """これから書き込むファイルに未コミットの変更が無いことを確かめる。"""
    found = sorted({path for path in paths if path in dirty.hashes})
    if found:
        raise UncommittedChangesError(
            message=f"コミットしていない変更があるファイルには書き込めません: {', '.join(found)}",
            paths=found,
            next_steps=["ワークツリーの変更をコミットするか戻してから再実行してください"],
        )


def changed_paths(
    plan: CommitPlan, before: DirtyFiles, written: list[Path]
) -> tuple[list[str], list[str]]:
    """この呼び出しが書き換えたパスと、利用者の変更と見分けられないパスを求める。"""
    after = snapshot_dirty(plan)
    touched = {path.relative_to(plan.worktree).as_posix() for path in written}
    unknown: set[str] = set()
    for path, digest in after.hashes.items():
        # 配信元のフォルダの外の差は、他のツール・エディタの変更として含めない
        if not _in_base(plan, path):
            continue
        if path not in before.hashes:
            touched.add(path)
        elif before.hashes[path] != digest:
            unknown.add(path)
    return sorted(touched - unknown), sorted(unknown)


def _not_configured_reason(source: ServedSource) -> str | None:
    """直コミットを使用できない理由を返す（使用できれば `None`）。"""
    if source.config.direct_commit is None:
        return "直コミットの設定が無い"
    if source.storage == "disk" or not source.is_git:
        return "disk の配信元である"
    if source.direct_commit_problems:
        return "; ".join(f"{item.path}: {item.rule}" for item in source.direct_commit_problems)
    return None


def _branch_worktree(source: ServedSource, repo_root: Path, branch: str) -> Path:
    """ブランチを HEAD が指す配信元のワークツリーを返す（無ければ送る）。"""
    for path, head in worktree_heads(repo_root):
        if head == branch and find_worktree(source, path) is not None:
            return path
    raise CommitWorktreeNotFoundError(
        message=f"{branch} を指すワークツリーがありません",
        branch=branch,
        next_steps=[f"配信元の worktrees に当たる場所へ {branch} のワークツリーを作ってください"],
    )


def _in_base(plan: CommitPlan, path: str) -> bool:
    """ワークツリーの直下からのパスが、配信元のフォルダの配下かを返す。"""
    return (plan.worktree / path).is_relative_to(plan.base)


def _file_hash(path: Path) -> str | None:
    """ファイルの内容のハッシュを返す（無ければ `None`）。"""
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_text(output: str | bytes) -> str:
    """git の標準出力を文字列にする。"""
    return output if isinstance(output, str) else output.decode("utf-8")
