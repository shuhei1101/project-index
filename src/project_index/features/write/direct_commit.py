"""直コミットの取得・コミット・プッシュ・照合・戻し。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, assert_never

from project_index.features.write.commit_plan import (
    CommitPlan,
    DirtyFiles,
    changed_paths,
    git_text,
    snapshot_dirty,
)
from project_index.features.write.types import CommitResult
from project_index.integrations.git import GitError, run_git
from project_index.shared.commit_errors import (
    FetchFailedError,
    PushFailedError,
    PushRejectedError,
    UncommittedChangesError,
    UnpushedCommitsError,
)
from project_index.shared.deadline import request_limits

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.shared.deadline import CallLimits, Deadline

logger = logging.getLogger(__name__)

# プッシュを止めた後の照合・戻し・応答の組み立てに残す秒数（NFR-15）
DIRECT_COMMIT_MARGIN_SEC = 8
# 生成の制限時間から除くプッシュの秒数（NFR-16）
DIRECT_COMMIT_PUSH_SEC = 5
# 取得とプッシュをするリモート（呼び出しで上書きしない）
REMOTE = "origin"
# 1 回の直コミットでプッシュを試す回数（断られたら 1 回だけやり直す）
PUSH_ATTEMPTS = 2
# 取得の前か取得の間に書き込みの期限を過ぎたときの次の手順
RETRY_LATER_STEP = "時間を置いてから再実行してください"

type PushState = Literal["pushed", "rejected", "failed", "unknown"]


@dataclass(frozen=True, slots=True, kw_only=True)
class PushOutcome:
    """プッシュの結果と、失敗したときの理由。"""

    state: PushState
    reason: str = ""


def sync_worktree(plan: CommitPlan, *, deadline: Deadline) -> str:
    """リモートのブランチを取得して早送りで取り込み、HEAD がリモートの追跡ブランチと同じことを確かめる。"""
    # 書き込みの期限を過ぎていれば取得を始めない
    seconds = deadline.remaining()
    if seconds <= 0:
        raise deadline.exceeded(RETRY_LATER_STEP)
    remote_ref = f"{REMOTE}/{plan.branch}"
    try:
        run_git(
            ["fetch", REMOTE, plan.branch],
            cwd=plan.worktree,
            timeout=seconds,
            limit_key=deadline.key,
        )
    except GitError as error:
        # 書き込みの期限で取得を止めた（リモートの障害と分ける）
        if error.timed_out:
            raise deadline.exceeded(RETRY_LATER_STEP) from error
        raise FetchFailedError(
            message=f"{REMOTE} の {plan.branch} を取得できません: {error.stderr}",
            stderr=error.stderr,
            next_steps=["リモートへの接続と認証を確認してから再実行してください"],
        ) from error
    try:
        run_git(["merge", "--ff-only", remote_ref], cwd=plan.worktree)
    except GitError as error:
        # 未コミットの変更が取り込む変更と重なる
        if "would be overwritten" in error.stderr or "commit your changes" in error.stderr:
            paths = [line.strip() for line in error.stderr.splitlines() if line.startswith("\t")]
            raise UncommittedChangesError(
                message=f"コミットしていない変更があるため取り込めません: {', '.join(paths)}",
                paths=paths,
                next_steps=["ワークツリーの変更をコミットするか戻してから再実行してください"],
            ) from error
        # それ以外は早送りで取り込めない（ローカルとリモートが分かれた）
        raise UnpushedCommitsError(
            message=f"{plan.worktree} を早送りで取り込めません: {error.stderr}",
            worktree=str(plan.worktree),
            next_steps=["ワークツリーのコミットをプッシュするか戻してから再実行してください"],
        ) from error
    counts = git_text(
        run_git(["rev-list", "--left-right", "--count", f"HEAD...{remote_ref}"], cwd=plan.worktree)
    ).split()
    ahead, behind = int(counts[0]), int(counts[1])
    # HEAD が追跡ブランチと違えば、プッシュしていないコミットがある
    if (ahead, behind) != (0, 0):
        raise UnpushedCommitsError(
            message=f"{plan.worktree} にプッシュしていないコミットがあります（先行 {ahead}・遅延 {behind}）",
            worktree=str(plan.worktree),
            ahead=ahead,
            behind=behind,
            next_steps=["ワークツリーのコミットをプッシュするか戻してから再実行してください"],
        )
    return _head(plan)


def commit_written(
    plan: CommitPlan, before: DirtyFiles, written: list[Path]
) -> tuple[str, list[str]]:
    """操作が書き込んだファイルと生成物だけをコミットする。"""
    paths, unknown = changed_paths(plan, before, written)
    # 生成が未コミットの変更のあるファイルを書き換えた
    if unknown:
        raise UncommittedChangesError(
            message=f"コミットしていない変更があるファイルを生成が書き換えました: {', '.join(unknown)}",
            paths=unknown,
            next_steps=["ワークツリーの変更をコミットするか戻してから再実行してください"],
        )
    # 書き換えたファイルが無ければコミットしない（HEAD をそのままプッシュする）
    if not paths:
        return _head(plan), []
    # `[`・`*` を含むパスを、パターンではなくファイル名として扱う
    run_git(["--literal-pathspecs", "add", "-A", "--", *paths], cwd=plan.worktree)
    # 他にステージされた変更をコミットに含めない
    run_git(
        ["--literal-pathspecs", "commit", "--only", "-m", plan.message, "--", *paths],
        cwd=plan.worktree,
    )
    return _head(plan), paths


def push_commit(plan: CommitPlan, sha: str, *, timeout: float, limit_key: str) -> PushOutcome:
    """コミットをプッシュし、断られた以外の失敗はリモートを取得し直して届いたかを照合する。"""
    # 時間が残っていなければプッシュを始めない
    if timeout <= 0:
        return PushOutcome(state="failed", reason="プッシュの時間が残っていない")
    try:
        run_git(
            ["push", "--porcelain", REMOTE, f"HEAD:refs/heads/{plan.branch}"],
            cwd=plan.worktree,
            timeout=timeout,
            limit_key=limit_key,
        )
    except GitError as error:
        rejected = [line for line in error.stdout.splitlines() if line.startswith("!")]
        # リモートに断られた
        if rejected:
            return PushOutcome(state="rejected", reason=f"{rejected[0]}\n{error.stderr}".strip())
        # 通信の失敗・制限時間で止めた: 届いたかを照合する
        return _verify_push(plan, sha, error.stderr)
    return PushOutcome(state="pushed")


def rollback(plan: CommitPlan, base: str, paths: list[str]) -> None:
    """作ったコミットを取り消し、書き込んだファイルと生成物を書き込みの前の内容に戻す。"""
    # 応答の上限を過ぎても、途中で止めずに元へ戻す
    with request_limits(None):
        _restore(plan, base, paths)


def _restore(plan: CommitPlan, base: str, paths: list[str]) -> None:
    """HEAD とファイルを基点に戻す。"""
    # HEAD だけを戻し、他の未コミットの変更とステージは残す
    if _head(plan) != base:
        run_git(["reset", "--soft", base], cwd=plan.worktree)
    # パスを付けない checkout はブランチの切り替えになるため、戻すパスが無ければここで終わる
    if not paths:
        return
    at_base = _paths_at(plan, base, paths)
    existing = [path for path in paths if path in at_base]
    created = [path for path in paths if path not in at_base]
    # 基点にあるパスはインデックスと作業ツリーを基点の内容にする
    if existing:
        run_git(["--literal-pathspecs", "checkout", base, "--", *existing], cwd=plan.worktree)
    # 基点に無いパスはインデックスから外してファイルを消す
    if created:
        run_git(
            [
                "--literal-pathspecs",
                "rm",
                "--cached",
                "--ignore-unmatch",
                "--quiet",
                "--",
                *created,
            ],
            cwd=plan.worktree,
        )
        for path in created:
            (plan.worktree / path).unlink(missing_ok=True)


def run_direct_commit(
    plan: CommitPlan,
    write_once: Callable[[DirtyFiles], list[Path]],
    *,
    limits: CallLimits,
) -> CommitResult:
    """取り込み・書き込み・コミット・プッシュを進め、断られたら 1 回だけやり直す。"""
    reason = ""
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        base = sync_worktree(plan, deadline=limits.write_deadline)
        before = snapshot_dirty(plan)
        written = _write_or_rollback(plan, base, before, write_once)
        try:
            sha, paths = commit_written(plan, before, written)
        except Exception:
            touched, _ = changed_paths(plan, before, written)
            rollback(plan, base, touched)
            raise
        outcome = push_commit(
            plan,
            sha,
            timeout=limits.respond_by.remaining() - DIRECT_COMMIT_MARGIN_SEC,
            limit_key=limits.respond_by.key,
        )
        match outcome.state:
            # 届いた
            case "pushed":
                return CommitResult(sha=sha, branch=plan.branch, retried=attempt > 1)
            case "rejected":
                rollback(plan, base, paths)
            # 届かない・結果が不明
            case "failed" | "unknown":
                rollback(plan, base, paths)
                raise _push_failed(plan, sha, outcome)
            case _:
                assert_never(outcome.state)
        reason = outcome.reason
        logger.warning("直コミットのプッシュが断られた（%s・%s 回目）", plan.branch, attempt)
        # やり直す前に書き込みの期限を過ぎていれば、やり直さない
        if limits.write_deadline.remaining() <= 0:
            break
    raise PushRejectedError(
        message=f"{plan.branch} へのプッシュが断られました: {reason}",
        reason=reason,
        next_steps=["リモートのブランチの保護の規則と、同時に書き込んでいる作業を確認してください"],
    )


def _write_or_rollback(
    plan: CommitPlan,
    base: str,
    before: DirtyFiles,
    write_once: Callable[[DirtyFiles], list[Path]],
) -> list[Path]:
    """書き込みを呼び、例外ならこの呼び出しが書き換えたパスを戻してから送り直す。"""
    try:
        return write_once(before)
    except Exception as error:
        touched, unknown = changed_paths(plan, before, [])
        # 利用者の変更と見分けられないパスがあれば戻さない
        if unknown:
            raise UncommittedChangesError(
                message=f"書き込みの失敗の後に戻せないファイルがあります: {', '.join(unknown)}",
                paths=unknown,
                next_steps=["ワークツリーの変更を確認してください"],
            ) from error
        if touched:
            rollback(plan, base, touched)
        raise


def _push_failed(plan: CommitPlan, sha: str, outcome: PushOutcome) -> PushFailedError:
    """届かない・結果が不明のプッシュのエラーを作る。"""
    unknown = outcome.state == "unknown"
    detail = f"結果は不明です（{sha}）" if unknown else outcome.reason
    return PushFailedError(
        message=f"{plan.branch} へプッシュできませんでした: {detail}",
        stderr=outcome.reason,
        unknown=unknown,
        commit=sha if unknown else "",
        next_steps=["リモートへの接続を確認してから再実行してください"],
    )


def _verify_push(plan: CommitPlan, sha: str, stderr: str) -> PushOutcome:
    """リモートを取得し直し、コミットが届いたかを照合する。"""
    try:
        run_git(
            ["fetch", REMOTE, plan.branch], cwd=plan.worktree, timeout=DIRECT_COMMIT_MARGIN_SEC / 2
        )
    except GitError as error:
        return PushOutcome(state="unknown", reason=f"{stderr}\n{error.stderr}".strip())
    try:
        run_git(["merge-base", "--is-ancestor", sha, f"{REMOTE}/{plan.branch}"], cwd=plan.worktree)
    except GitError:
        return PushOutcome(state="failed", reason=stderr)
    return PushOutcome(state="pushed")


def _paths_at(plan: CommitPlan, revision: str, paths: list[str]) -> set[str]:
    """パスのうち、リビジョンにあるものを 1 回の呼び出しで求める。"""
    # `-z` の出力は、日本語のパスにも引用符とエスケープが付かない
    output = git_text(
        run_git(["ls-tree", "-r", "-z", "--name-only", revision, "--", *paths], cwd=plan.worktree)
    )
    return {path for path in output.split("\0") if path}


def _head(plan: CommitPlan) -> str:
    """ワークツリーの HEAD の SHA を返す。"""
    return git_text(run_git(["rev-parse", "HEAD"], cwd=plan.worktree)).strip()
