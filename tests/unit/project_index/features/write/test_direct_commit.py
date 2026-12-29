from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.write import direct_commit as direct_commit_module
from project_index.features.write.commit_plan import (
    CommitPlan,
    DirtyFiles,
    snapshot_dirty,
)
from project_index.features.write.direct_commit import (
    commit_written,
    push_commit,
    rollback,
    run_direct_commit,
    sync_worktree,
)
from project_index.integrations import git as git_module
from project_index.integrations.git import GitError
from project_index.shared.commit_errors import (
    DirectCommitGeneratorError,
    FetchFailedError,
    PushFailedError,
    PushRejectedError,
    UncommittedChangesError,
    UnpushedCommitsError,
)
from project_index.shared.deadline import (
    CallLimits,
    Deadline,
    RequestLimits,
    request_limits,
    start_deadline,
)
from project_index.shared.errors import WriteDeadlineExceededError

if TYPE_CHECKING:
    from collections.abc import Callable


WRITE_DEADLINE_SEC = 32


RESPOND_BY_SEC = 48


RESPOND_KEY = "timeouts.docs_mcp_response_sec"


@dataclass(frozen=True)
class Remote:
    """テスト用のベアリポジトリと、develop・data のワークツリーを持つクローン。"""

    bare: Path
    clone: Path
    develop: Path
    data: Path


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """コミットの作成者と、端末の git の設定を読まないことを決める。"""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "tester")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "tester@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "tester")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "tester@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


@pytest.fixture
def remote(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
) -> Remote:
    """ベアリポジトリ・クローン本体（master）・develop と data のワークツリーを作る。"""
    bare = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--bare", "-b", "master", str(bare))
    clone = git_repo(
        {"docs/a.yaml": "id: a\n", "memo.txt": "memo\n"}, name="clone", branch="master"
    )
    run_git(clone, "remote", "add", "origin", str(bare))
    run_git(clone, "branch", "develop")
    run_git(clone, "branch", "data")
    run_git(clone, "push", "origin", "master", "develop", "data")
    develop = clone / ".claude" / "worktrees" / "develop"
    data = clone / ".claude" / "worktrees" / "data"
    run_git(clone, "worktree", "add", str(develop), "develop")
    run_git(clone, "worktree", "add", str(data), "data")
    run_git(develop, "branch", "--set-upstream-to=origin/develop")
    run_git(data, "branch", "--set-upstream-to=origin/data")
    return Remote(bare=bare, clone=clone, develop=develop, data=data)


@pytest.fixture
def plan(remote: Remote) -> CommitPlan:
    """develop へ直コミットする計画を返す。"""
    return CommitPlan(
        source_id="sample",
        branch="develop",
        worktree=remote.develop,
        repo=remote.clone / ".git",
        message="docs: note を追加する",
        base=remote.develop,
    )


@pytest.fixture
def limits() -> CallLimits:
    """書き込みの期限と応答の上限を今から数える期限を返す。"""
    started = time.monotonic()
    return CallLimits(
        write_deadline=Deadline(
            limit_sec=WRITE_DEADLINE_SEC,
            key="timeouts.docs_mcp_write_deadline_sec",
            started=started,
        ),
        respond_by=Deadline(limit_sec=RESPOND_BY_SEC, key=RESPOND_KEY, started=started),
    )


def _deadline(limit_sec: float) -> Deadline:
    """今から数える書き込みの期限を返す。"""
    return Deadline(
        limit_sec=limit_sec, key="timeouts.docs_mcp_write_deadline_sec", started=time.monotonic()
    )


def _record_git(
    monkeypatch: pytest.MonkeyPatch, *, timed_out: str | None = None
) -> list[list[str]]:
    """git の引数を記録して本物を呼ぶ偽物にし、`timed_out` のサブコマンドは期限で止めた失敗にする。"""
    calls: list[list[str]] = []

    def fake(
        args: list[str],
        *,
        cwd: Path,
        timeout: float | None = None,
        limit_key: str = "timeouts.git_sec",
    ) -> str | bytes:
        calls.append(list(args))
        if args[0] == timed_out:
            raise GitError(list(args), -1, "10 秒を超えたため止めました", timed_out=True)
        return git_module.run_git(args, cwd=cwd, timeout=timeout, limit_key=limit_key)

    monkeypatch.setattr(direct_commit_module, "run_git", fake)
    return calls


def _push_from_other_clone(
    tmp_path: Path, remote: Remote, run_git: Callable[..., str], files: dict[str, str]
) -> None:
    """別のクローンから develop へ 1 コミットをプッシュする。"""
    other = tmp_path / "other"
    run_git(tmp_path, "clone", "-b", "develop", str(remote.bare), str(other))
    for name, content in files.items():
        (other / name).write_text(content, encoding="utf-8")
    run_git(other, "add", "-A")
    run_git(other, "commit", "-m", "other")
    run_git(other, "push", "origin", "develop")


def _install_hook(remote: Remote, name: str, script: str) -> None:
    """ベアリポジトリにフックを置く。"""
    hook = remote.bare / "hooks" / name
    hook.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    hook.chmod(0o755)


def test_sync_worktree(
    tmp_path: Path, remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """先に進んだリモートを取り込む（正常系）。"""
    # 準備
    _push_from_other_clone(tmp_path, remote, run_git, {"other.txt": "other\n"})
    remote_head = run_git(remote.bare, "rev-parse", "develop").strip()
    # 実行
    result = sync_worktree(plan, deadline=_deadline(10))
    # 検証
    assert result == remote_head
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == remote_head


def test_sync_worktree_when_unpushed(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """未プッシュのコミット（異常系）。"""
    # 準備
    local = commit_all(remote.develop, {"local.txt": "local\n"})
    # 実行・検証
    with pytest.raises(UnpushedCommitsError, match="先行 1"):
        sync_worktree(plan, deadline=_deadline(10))
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == local


def test_sync_worktree_when_fetch_failed(
    tmp_path: Path, remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """リモートに接続できない（異常系）。"""
    # 準備
    run_git(remote.clone, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    # 実行・検証
    with pytest.raises(FetchFailedError, match="取得できません"):
        sync_worktree(plan, deadline=_deadline(10))


def test_sync_worktree_when_overwritten(
    tmp_path: Path, remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """未コミットの変更が取り込む変更と重なる（異常系）。"""
    # 準備
    _push_from_other_clone(tmp_path, remote, run_git, {"memo.txt": "remote\n"})
    (remote.develop / "memo.txt").write_text("local\n", encoding="utf-8")
    # 実行・検証
    with pytest.raises(UncommittedChangesError, match=r"memo\.txt"):
        sync_worktree(plan, deadline=_deadline(10))


def test_sync_worktree_when_fetch_deadline(
    plan: CommitPlan, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取得を書き込みの期限で止めた（異常系）。"""
    # 準備
    calls = _record_git(monkeypatch, timed_out="fetch")
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限") as exc_info:
        sync_worktree(plan, deadline=_deadline(10))
    assert exc_info.value.next_steps == ["時間を置いてから再実行してください"]
    assert [call[0] for call in calls] == ["fetch"]


def test_sync_worktree_when_deadline_passed(
    plan: CommitPlan, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取得の前に書き込みの期限を過ぎている（異常系）。"""
    # 準備
    calls = _record_git(monkeypatch)
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        sync_worktree(plan, deadline=_deadline(0))
    assert calls == []


def test_commit_written(remote: Remote, plan: CommitPlan, run_git: Callable[..., str]) -> None:
    """書き込んだファイルと生成物だけ（正常系）。"""
    # 準備
    (remote.develop / "memo.txt").write_text("changed\n", encoding="utf-8")
    before = snapshot_dirty(plan)
    note = remote.develop / "docs" / "n1.yaml"
    note.write_text("id: n1\n", encoding="utf-8")
    (remote.develop / "docs" / "index.md").write_text("# 一覧\n", encoding="utf-8")
    # 実行
    sha, paths = commit_written(plan, before, [note])
    # 検証
    committed = run_git(remote.develop, "show", "--name-only", "--format=", sha).split()
    assert sorted(committed) == ["docs/index.md", "docs/n1.yaml"]
    assert sorted(paths) == ["docs/index.md", "docs/n1.yaml"]
    assert run_git(remote.develop, "status", "--porcelain").strip() == "M memo.txt"


def test_commit_written_when_staged_other(
    remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """他にステージされた変更（正常系）。"""
    # 準備
    (remote.develop / "memo.txt").write_text("changed\n", encoding="utf-8")
    run_git(remote.develop, "add", "memo.txt")
    before = snapshot_dirty(plan)
    note = remote.develop / "docs" / "n1.yaml"
    note.write_text("id: n1\n", encoding="utf-8")
    # 実行
    sha, _ = commit_written(plan, before, [note])
    # 検証
    committed = run_git(remote.develop, "show", "--name-only", "--format=", sha).split()
    assert committed == ["docs/n1.yaml"]
    assert run_git(remote.develop, "diff", "--cached", "--name-only").split() == ["memo.txt"]


def test_commit_written_when_generator_touched_dirty(
    remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """生成が未コミットの変更のあるファイルを書き換えた（異常系）。"""
    # 準備
    index = remote.develop / "docs" / "index.md"
    index.write_text("# 前\n", encoding="utf-8")
    before = snapshot_dirty(plan)
    head = run_git(remote.develop, "rev-parse", "HEAD").strip()
    note = remote.develop / "docs" / "n1.yaml"
    note.write_text("id: n1\n", encoding="utf-8")
    index.write_text("# 後\n", encoding="utf-8")
    # 実行・検証
    with pytest.raises(UncommittedChangesError, match=r"docs/index\.md"):
        commit_written(plan, before, [note])
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == head


def test_commit_written_when_special_characters(
    remote: Remote,
    plan: CommitPlan,
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """パターンの文字を含むパスを、ファイル名としてコミットする（正常系）。"""
    # 準備
    commit_all(remote.develop, {"docs/a1.yaml": "id: a1\n"})
    (remote.develop / "docs" / "a1.yaml").write_text("id: changed\n", encoding="utf-8")
    before = snapshot_dirty(plan)
    note = remote.develop / "docs" / "a[1].yaml"
    note.write_text("id: n1\n", encoding="utf-8")
    # 実行
    sha, _ = commit_written(plan, before, [note])
    # 検証
    committed = run_git(remote.develop, "show", "--name-only", "--format=", sha).split()
    assert committed == ["docs/a[1].yaml"]
    assert run_git(remote.develop, "status", "--porcelain").strip() == "M docs/a1.yaml"


def test_push_commit(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """届く（正常系）。"""
    # 準備
    sha = commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    # 実行
    result = push_commit(plan, sha, timeout=10, limit_key=RESPOND_KEY)
    # 検証
    assert result.state == "pushed"
    assert run_git(remote.bare, "rev-parse", "develop").strip() == sha


def test_push_commit_when_rejected(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str]
) -> None:
    """断られる（正常系）。"""
    # 準備
    _install_hook(remote, "pre-receive", "echo 'denied by policy' >&2\nexit 1")
    sha = commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    # 実行
    result = push_commit(plan, sha, timeout=10, limit_key=RESPOND_KEY)
    # 検証
    assert result.state == "rejected"
    assert result.reason != ""


def test_push_commit_when_delivered_but_failed(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """届いた後に失敗が返る（正常系）。"""
    # 準備
    _install_hook(remote, "post-receive", "sleep 5")
    sha = commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    # 実行
    result = push_commit(plan, sha, timeout=1, limit_key=RESPOND_KEY)
    # 検証
    assert result.state == "pushed"
    assert run_git(remote.bare, "rev-parse", "develop").strip() == sha


def test_push_commit_when_unreachable(
    tmp_path: Path,
    remote: Remote,
    plan: CommitPlan,
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """届かない（正常系）。"""
    # 準備
    run_git(remote.clone, "remote", "set-url", "--push", "origin", str(tmp_path / "missing.git"))
    sha = commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    # 実行
    result = push_commit(plan, sha, timeout=10, limit_key=RESPOND_KEY)
    # 検証
    assert result.state == "failed"


def test_push_commit_when_no_time(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """時間が残っていない（正常系）。"""
    # 準備
    remote_head = run_git(remote.bare, "rev-parse", "develop").strip()
    sha = commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    # 実行
    result = push_commit(plan, sha, timeout=0, limit_key=RESPOND_KEY)
    # 検証
    assert result.state == "failed"
    assert run_git(remote.bare, "rev-parse", "develop").strip() == remote_head


def test_rollback(remote: Remote, plan: CommitPlan, run_git: Callable[..., str]) -> None:
    """コミットとファイルを戻す（正常系）。"""
    # 準備
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()
    (remote.develop / "memo.txt").write_text("staged\n", encoding="utf-8")
    run_git(remote.develop, "add", "memo.txt")
    (remote.develop / "docs" / "n1.yaml").write_text("id: n1\n", encoding="utf-8")
    (remote.develop / "docs" / "a.yaml").write_text("id: a2\n", encoding="utf-8")
    run_git(remote.develop, "add", "docs/n1.yaml", "docs/a.yaml")
    run_git(remote.develop, "commit", "-m", "x", "--", "docs/n1.yaml", "docs/a.yaml")
    # 実行
    rollback(plan, base, ["docs/n1.yaml", "docs/a.yaml"])
    # 検証
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert not (remote.develop / "docs" / "n1.yaml").exists()
    assert (remote.develop / "docs" / "a.yaml").read_text(encoding="utf-8") == "id: a\n"
    assert run_git(remote.develop, "diff", "--cached", "--name-only").split() == ["memo.txt"]


def test_rollback_when_respond_by_passed(
    remote: Remote, plan: CommitPlan, run_git: Callable[..., str]
) -> None:
    """応答の上限を過ぎても元へ戻す（正常系）。"""
    # 準備
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()
    (remote.develop / "docs" / "a.yaml").write_text("id: a2\n", encoding="utf-8")
    run_git(remote.develop, "commit", "-am", "x")
    passed = RequestLimits(
        source_load=start_deadline("source_load_sec"),
        respond_by=Deadline(limit_sec=1, key=RESPOND_KEY, started=0, clock=lambda: 10),
    )
    # 実行
    with request_limits(passed):
        rollback(plan, base, ["docs/a.yaml"])
    # 検証
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert (remote.develop / "docs" / "a.yaml").read_text(encoding="utf-8") == "id: a\n"


def test_rollback_when_many(
    remote: Remote,
    plan: CommitPlan,
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """件数によらず、git を決まった回数だけ呼ぶ（正常系）。"""
    # 準備
    existing = [f"docs/old{index:02}.yaml" for index in range(20)]
    created = [f"docs/new{index:02}.yaml" for index in range(20)]
    base = commit_all(remote.develop, dict.fromkeys(existing, "id: old\n"))
    commit_all(remote.develop, dict.fromkeys([*existing, *created], "id: changed\n"))
    calls = _record_git(monkeypatch)
    # 実行
    rollback(plan, base, [*existing, *created])
    # 検証
    restored = {(remote.develop / path).read_text(encoding="utf-8") for path in existing}
    assert restored == {"id: old\n"}
    assert [path for path in created if (remote.develop / path).exists()] == []
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert run_git(remote.develop, "status", "--porcelain").strip() == ""
    subcommands = [name for call in calls for name in call if name in {"ls-tree", "checkout", "rm"}]
    assert sorted(subcommands) == ["checkout", "ls-tree", "rm"]


def test_rollback_when_special_characters(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """パターンの文字と日本語を含むパスを、ファイル名として戻す（正常系）。"""
    # 準備
    base = commit_all(
        remote.develop,
        {
            "docs/a[1].yaml": "id: old\n",
            "docs/日本.yaml": "id: old\n",
            "docs/a1.yaml": "id: old\n",
        },
    )
    commit_all(remote.develop, {"docs/a[1].yaml": "id: new\n", "docs/日本.yaml": "id: new\n"})
    (remote.develop / "docs" / "a1.yaml").write_text("id: changed\n", encoding="utf-8")
    # 実行
    rollback(plan, base, ["docs/a[1].yaml", "docs/日本.yaml"])
    # 検証
    docs = remote.develop / "docs"
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert (docs / "a[1].yaml").read_text(encoding="utf-8") == "id: old\n"
    assert (docs / "日本.yaml").read_text(encoding="utf-8") == "id: old\n"
    assert (docs / "a1.yaml").read_text(encoding="utf-8") == "id: changed\n"


def test_rollback_when_no_paths(
    remote: Remote, plan: CommitPlan, commit_all: Callable[..., str], run_git: Callable[..., str]
) -> None:
    """戻すパスが無い（正常系）。"""
    # 準備
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()
    commit_all(remote.develop, {"docs/n1.yaml": "id: n1\n"})
    (remote.develop / "memo.txt").write_text("changed\n", encoding="utf-8")
    # 実行
    rollback(plan, base, [])
    # 検証
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert (remote.develop / "memo.txt").read_text(encoding="utf-8") == "changed\n"


def test_run_direct_commit(
    remote: Remote, plan: CommitPlan, limits: CallLimits, run_git: Callable[..., str]
) -> None:
    """1 回で届く（正常系）。"""
    # 準備
    remote_before = run_git(remote.bare, "rev-parse", "develop").strip()

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        note = remote.develop / "docs" / "n1.yaml"
        note.write_text("id: n1\n", encoding="utf-8")
        return [note]

    # 実行
    result = run_direct_commit(plan, write_once, limits=limits)
    # 検証
    assert result.retried is False
    assert result.branch == "develop"
    assert run_git(remote.bare, "rev-parse", "develop").strip() == result.sha
    assert run_git(remote.bare, "rev-parse", f"{result.sha}~1").strip() == remote_before


def test_run_direct_commit_when_rejected_once(
    remote: Remote, plan: CommitPlan, limits: CallLimits, run_git: Callable[..., str]
) -> None:
    """1 回断られる（正常系）。"""
    # 準備
    marker = remote.bare / "rejected-once"
    _install_hook(
        remote, "pre-receive", f'if [ ! -f "{marker}" ]; then touch "{marker}"; exit 1; fi\nexit 0'
    )
    remote_before = run_git(remote.bare, "rev-parse", "develop").strip()
    calls: list[int] = []

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        calls.append(1)
        note = remote.develop / "docs" / "n1.yaml"
        note.write_text("id: n1\n", encoding="utf-8")
        return [note]

    # 実行
    result = run_direct_commit(plan, write_once, limits=limits)
    # 検証
    assert len(calls) == 2
    assert result.retried is True
    assert run_git(remote.bare, "rev-parse", "develop").strip() == result.sha
    assert run_git(remote.bare, "rev-parse", f"{result.sha}~1").strip() == remote_before


def test_run_direct_commit_when_rejected_twice(
    remote: Remote, plan: CommitPlan, limits: CallLimits, run_git: Callable[..., str]
) -> None:
    """2 回断られる（異常系）。"""
    # 準備
    _install_hook(remote, "pre-receive", "exit 1")
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        note = remote.develop / "docs" / "n1.yaml"
        note.write_text("id: n1\n", encoding="utf-8")
        return [note]

    # 実行・検証
    with pytest.raises(PushRejectedError, match="断られました"):
        run_direct_commit(plan, write_once, limits=limits)
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert run_git(remote.develop, "status", "--porcelain").strip() == ""


def test_run_direct_commit_when_rejected_after_deadline(
    remote: Remote, plan: CommitPlan, limits: CallLimits, run_git: Callable[..., str]
) -> None:
    """1 回目に断られて取り消した時点で、書き込みの期限を過ぎている（異常系）。"""
    # 準備
    _install_hook(remote, "pre-receive", "exit 1")
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()
    now = [0.0]
    expiring = CallLimits(
        write_deadline=Deadline(
            limit_sec=WRITE_DEADLINE_SEC,
            key="timeouts.docs_mcp_write_deadline_sec",
            started=0,
            clock=lambda: now[0],
        ),
        respond_by=limits.respond_by,
    )
    calls: list[int] = []

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        calls.append(1)
        now[0] = WRITE_DEADLINE_SEC + 1
        note = remote.develop / "docs" / "n1.yaml"
        note.write_text("id: n1\n", encoding="utf-8")
        return [note]

    # 実行・検証
    with pytest.raises(PushRejectedError, match="断られました"):
        run_direct_commit(plan, write_once, limits=expiring)
    assert len(calls) == 1
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert run_git(remote.develop, "status", "--porcelain").strip() == ""


def test_run_direct_commit_when_write_failed(
    remote: Remote, plan: CommitPlan, limits: CallLimits, run_git: Callable[..., str]
) -> None:
    """書き込みが例外（異常系）。"""
    # 準備
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        (remote.develop / "docs" / "n1.yaml").write_text("id: n1\n", encoding="utf-8")
        (remote.develop / "docs" / "a.yaml").write_text("id: a2\n", encoding="utf-8")
        raise DirectCommitGeneratorError(message="生成が失敗しました")

    # 実行・検証
    with pytest.raises(DirectCommitGeneratorError, match="生成が失敗しました"):
        run_direct_commit(plan, write_once, limits=limits)
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
    assert run_git(remote.develop, "status", "--porcelain").strip() == ""


def test_run_direct_commit_when_push_failed(
    tmp_path: Path,
    remote: Remote,
    plan: CommitPlan,
    limits: CallLimits,
    run_git: Callable[..., str],
) -> None:
    """届かない（異常系）。"""
    # 準備
    run_git(remote.clone, "remote", "set-url", "--push", "origin", str(tmp_path / "missing.git"))
    base = run_git(remote.develop, "rev-parse", "HEAD").strip()

    def write_once(_dirty: DirtyFiles) -> list[Path]:
        note = remote.develop / "docs" / "n1.yaml"
        note.write_text("id: n1\n", encoding="utf-8")
        return [note]

    # 実行・検証
    with pytest.raises(PushFailedError, match="プッシュできませんでした"):
        run_direct_commit(plan, write_once, limits=limits)
    assert run_git(remote.develop, "rev-parse", "HEAD").strip() == base
