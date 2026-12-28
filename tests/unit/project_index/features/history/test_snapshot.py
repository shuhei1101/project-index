from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.history import snapshot as snapshot_module
from project_index.features.history.snapshot import SnapshotStore
from project_index.shared.background import BackgroundGate

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


@pytest.fixture
def archive_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """`git archive` の呼び出しを数える包みを差し込み、呼ばれた引数を返す。"""
    calls: list[list[str]] = []
    real = snapshot_module.run_git

    def counting(args: Sequence[str], **kwargs: object) -> object:
        calls.append(list(args))
        return cast("Callable[..., object]", real)(args, **kwargs)

    monkeypatch.setattr(snapshot_module, "run_git", counting)
    return calls


@pytest.fixture
def archive_timeouts(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """`git archive` に指定した `timeout` を記録する包みを差し込み、記録した値を返却する。"""
    timeouts: list[object] = []
    real = snapshot_module.run_git

    def recording(args: Sequence[str], **kwargs: object) -> object:
        # git archive の呼び出しだけ、指定した timeout（指定が無ければ None）を記録する
        if list(args)[:1] == ["archive"]:
            timeouts.append(kwargs.get("timeout"))
        return cast("Callable[..., object]", real)(args, **kwargs)

    monkeypatch.setattr(snapshot_module, "run_git", recording)
    return timeouts


_DAY_SEC = 24 * 60 * 60


def _wait_pruned(store: SnapshotStore) -> None:
    """裏の削除が終わる（`pruning` が `False` になる）まで待つ。"""
    deadline = time.monotonic() + 10
    while store.pruning:
        assert time.monotonic() < deadline, "裏の削除が 10 秒で終わらなかった"
        time.sleep(0.01)


def _repo_dir(snapshots: Path, repo_root: Path) -> Path:
    """repo の書き出しを置くフォルダを返却する。"""
    return snapshots / hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:12]


def _place(folder: Path, *, size: int = 1, age_days: float = 0) -> Path:
    """`size` バイトのファイル 1 つを持つ書き出しのフォルダを作り、更新日時を `age_days` 日前にする。"""
    folder.mkdir(parents=True)
    (folder / "a.yaml").write_bytes(b"x" * size)
    stamp = time.time() - age_days * _DAY_SEC
    os.utime(folder, (stamp, stamp))
    return folder


def test_snapshot_store_checkout(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """commit の内容を書き出す（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    commit_all(root, {"a.yaml": "a: 2\n"})
    store = SnapshotStore(tmp_path / "snapshots")
    # 実行
    result = store.checkout(root, first)
    # 検証
    assert (result / "a.yaml").read_text(encoding="utf-8") == "a: 1\n"
    assert not list(result.parent.glob("*.tmp"))


def test_snapshot_store_checkout_when_cached(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    archive_calls: list[list[str]],
    archive_timeouts: list[object],
) -> None:
    """2 回目は git を呼ばない（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    store = SnapshotStore(tmp_path / "snapshots")
    # 実行
    store.checkout(root, commit)
    store.checkout(root, commit)
    # 検証
    assert [call for call in archive_calls if call[0] == "archive"] == [
        ["archive", "--format=tar", commit]
    ]
    assert archive_timeouts == [20]


def test_snapshot_store_checkout_when_concurrent(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    archive_calls: list[list[str]],
) -> None:
    """同時の書き出しは 1 回（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    store = SnapshotStore(tmp_path / "snapshots")
    # 実行
    with ThreadPoolExecutor(max_workers=4) as executor:

        def checkout(_: int) -> Path:
            return store.checkout(root, commit)

        results = list(executor.map(checkout, range(4)))
    # 検証
    assert len(set(results)) == 1
    assert len([call for call in archive_calls if call[0] == "archive"]) == 1


def test_snapshot_store_checkout_when_over_keep(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """古い書き出しを削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    third = commit_all(root, {"a.yaml": "a: 3\n"})
    store = SnapshotStore(tmp_path / "snapshots", keep=2)
    # 実行
    first_dir = store.checkout(root, first)
    second_dir = store.checkout(root, second)
    third_dir = store.checkout(root, third)
    _wait_pruned(store)
    # 検証
    assert not first_dir.exists()
    assert second_dir.exists()
    assert third_dir.exists()


@pytest.mark.parametrize(
    ("first_ns", "second_ns"),
    [
        pytest.param(2_000_000_000, 1_000_000_000, id="before"),
        pytest.param(1_000_000_000, 1_000_000_000, id="same"),
    ],
)
def test_snapshot_store_checkout_when_over_keep_same_mtime(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    first_ns: int,
    second_ns: int,
) -> None:
    """更新日時が同じか前後しても、今のものの 1 つ前を残す（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    third = commit_all(root, {"a.yaml": "a: 3\n"})
    store = SnapshotStore(tmp_path / "snapshots", keep=2)
    first_dir = store.checkout(root, first)
    second_dir = store.checkout(root, second)
    os.utime(first_dir, ns=(first_ns, first_ns))
    os.utime(second_dir, ns=(second_ns, second_ns))
    # 実行
    third_dir = store.checkout(root, third)
    _wait_pruned(store)
    # 検証
    assert not first_dir.exists()
    assert second_dir.exists()
    assert third_dir.exists()


def test_snapshot_store_checkout_when_over_keep_previous_process(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """前のプロセスの書き出しは更新日時の古いものから削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    third = commit_all(root, {"a.yaml": "a: 3\n"})
    previous = SnapshotStore(tmp_path / "snapshots")
    first_dir = previous.checkout(root, first)
    second_dir = previous.checkout(root, second)
    os.utime(first_dir, ns=(1_000_000_000, 1_000_000_000))
    os.utime(second_dir, ns=(2_000_000_000, 2_000_000_000))
    store = SnapshotStore(tmp_path / "snapshots", keep=2)
    # 実行
    third_dir = store.checkout(root, third)
    _wait_pruned(store)
    # 検証
    assert not first_dir.exists()
    assert second_dir.exists()
    assert third_dir.exists()


def _timing_out_archive(monkeypatch: pytest.MonkeyPatch, commits: set[str]) -> None:
    """`commits` の `git archive` だけ、待ち時間の上限を超えたときと同じ失敗を送る包みに差し替える。"""
    from project_index.integrations.git import GitError

    real = snapshot_module.run_git

    def timing_out(args: Sequence[str], **kwargs: object) -> object:
        values = list(args)
        if values[:1] == ["archive"] and values[-1] in commits:
            raise GitError(
                values,
                -1,
                "5 秒・設定のキー timeouts.docs_mcp_response_sec を超えたため止めました",
                timed_out=True,
                limit_sec=5,
                limit_key="timeouts.docs_mcp_response_sec",
            )
        return cast("Callable[..., object]", real)(args, **kwargs)

    monkeypatch.setattr(snapshot_module, "run_git", timing_out)


def test_snapshot_store_checkout_when_timed_out(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """待ち時間の上限を超えたら止めた処理と理由を送る（異常系）。"""
    from project_index.shared.errors import RevisionExportTimeoutError

    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    _timing_out_archive(monkeypatch, {commit})
    store = SnapshotStore(tmp_path / "snapshots")
    # 実行・検証
    with pytest.raises(RevisionExportTimeoutError, match=commit) as caught:
        store.checkout(root, commit)
    assert caught.value.operation == "revision_export"
    assert caught.value.commit == commit
    assert caught.value.limit_sec == 5
    assert caught.value.limit_key == "timeouts.docs_mcp_response_sec"
    assert "5 秒・設定のキー timeouts.docs_mcp_response_sec" in str(caught.value)
    assert not list((tmp_path / "snapshots").glob(f"*/{commit}"))
    assert not list((tmp_path / "snapshots").glob(f"*/{commit}.tmp"))


def test_snapshot_store_checkout_later(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """裏で書き出す（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    store = SnapshotStore(tmp_path / "snapshots")
    gate = threading.Event()
    original = store.checkout

    def gated_checkout(repo_root: Path, target: str) -> Path:
        gate.wait(10)
        return original(repo_root, target)

    monkeypatch.setattr(store, "checkout", gated_checkout)
    # 実行
    thread = store.checkout_later([(root, commit)])
    exporting_before = store.exporting
    exported_before = list((tmp_path / "snapshots").glob(f"*/{commit}"))
    gate.set()
    thread.join(timeout=30)
    # 検証
    assert exporting_before is True
    assert exported_before == []
    assert len(list((tmp_path / "snapshots").glob(f"*/{commit}"))) == 1
    assert store.exporting is False


def test_snapshot_store_checkout_later_when_timed_out(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """上限で止まった書き出しを飛ばして次へ進む（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    _timing_out_archive(monkeypatch, {first})
    store = SnapshotStore(tmp_path / "snapshots")
    # 実行
    with caplog.at_level(logging.WARNING, logger=snapshot_module.__name__):
        thread = store.checkout_later([(root, first), (root, second)])
        thread.join(timeout=30)
    # 検証
    assert list((tmp_path / "snapshots").glob(f"*/{first}")) == []
    assert len(list((tmp_path / "snapshots").glob(f"*/{second}"))) == 1
    assert len([record for record in caplog.records if record.levelno == logging.WARNING]) == 1
    assert store.exporting is False


def test_snapshot_store_checkout_later_when_foreground(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """要求の応答中は commit ごとに休む（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    slept: list[float] = []
    gate = BackgroundGate(sleep=slept.append)
    store = SnapshotStore(tmp_path / "snapshots", gate=gate)
    # 実行
    with gate.foreground():
        thread = store.checkout_later([(root, first), (root, second)])
        thread.join(timeout=30)
    # 検証
    assert len(list((tmp_path / "snapshots").glob(f"*/{first}"))) == 1
    assert len(list((tmp_path / "snapshots").glob(f"*/{second}"))) == 1
    assert len(slept) == 2


def test_snapshot_store_checkout_when_expired(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """期限を過ぎた書き出しと `.tmp` を削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    snapshots = tmp_path / "snapshots"
    repo_dir = _repo_dir(snapshots, root)
    old = _place(repo_dir / ("a" * 40), age_days=8)
    old_tmp = _place(repo_dir / f"{'b' * 40}.tmp", age_days=8)
    recent = _place(repo_dir / ("c" * 40), age_days=1)
    recent_tmp = _place(repo_dir / f"{'d' * 40}.tmp", age_days=1)
    store = SnapshotStore(snapshots, retention_days=7)
    # 実行
    with caplog.at_level(logging.INFO, logger=snapshot_module.__name__):
        exported = store.checkout(root, commit)
        _wait_pruned(store)
    # 検証
    assert not old.exists()
    assert not old_tmp.exists()
    assert recent.exists()
    assert recent_tmp.exists()
    assert exported.exists()
    assert (
        len([r for r in caplog.records if "リビジョンの書き出しを削除した" in r.getMessage()]) == 1
    )


def test_snapshot_store_checkout_when_over_max_bytes(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
) -> None:
    """容量を超えた分を使用した順の古いものから削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    snapshots = tmp_path / "snapshots"
    oldest = _place(_repo_dir(snapshots, root) / ("a" * 40), size=100, age_days=2)
    newer = _place(snapshots / "otherrepo000" / ("b" * 40), size=100, age_days=1)
    tmp = _place(snapshots / "otherrepo000" / f"{'c' * 40}.tmp", size=100, age_days=3)
    # 書き出した後の合計（100 * 3 + a.yaml の 5 バイト）は上限を 5 バイトのみ超える
    store = SnapshotStore(snapshots, max_bytes=300)
    # 実行
    exported = store.checkout(root, commit)
    _wait_pruned(store)
    # 検証
    assert not oldest.exists()
    assert newer.exists()
    assert tmp.exists()
    assert exported.exists()


def test_snapshot_store_checkout_when_repo_emptied(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
) -> None:
    """書き出しの無くなった repo のフォルダを削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    snapshots = tmp_path / "snapshots"
    _place(snapshots / "otherrepo000" / ("a" * 40), age_days=8)
    store = SnapshotStore(snapshots, retention_days=7)
    # 実行
    exported = store.checkout(root, commit)
    _wait_pruned(store)
    # 検証
    assert not (snapshots / "otherrepo000").exists()
    assert exported.parent.exists()


def test_snapshot_store_checkout_when_no_limits(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """上限が無い場合は削除しない（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    third = commit_all(root, {"a.yaml": "a: 3\n"})
    snapshots = tmp_path / "snapshots"
    old = _place(_repo_dir(snapshots, root) / ("a" * 40), age_days=30)
    store = SnapshotStore(snapshots)
    # 実行
    with caplog.at_level(logging.INFO, logger=snapshot_module.__name__):
        exported = [store.checkout(root, commit) for commit in (first, second, third)]
        _wait_pruned(store)
    # 検証
    assert old.exists()
    assert all(folder.exists() for folder in exported)
    assert not [r for r in caplog.records if "リビジョンの書き出しを削除した" in r.getMessage()]


def test_snapshot_store_checkout_when_delete_fails(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """削除できないフォルダを警告に残して次へ進む（異常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    snapshots = tmp_path / "snapshots"
    repo_dir = _repo_dir(snapshots, root)
    locked = _place(repo_dir / ("a" * 40), age_days=8)
    other = _place(repo_dir / ("b" * 40), age_days=8)
    real = snapshot_module.shutil.rmtree

    def failing(path: Path, *args: object, **kwargs: object) -> None:
        # 片方のフォルダの場合のみ削除に失敗する
        if Path(path) == locked:
            raise PermissionError(13, "Permission denied", str(path))
        cast("Callable[..., None]", real)(path, *args, **kwargs)

    monkeypatch.setattr(snapshot_module.shutil, "rmtree", failing)
    store = SnapshotStore(snapshots, retention_days=7)
    # 実行
    with caplog.at_level(logging.WARNING, logger=snapshot_module.__name__):
        exported = store.checkout(root, commit)
        _wait_pruned(store)
    # 検証
    assert not other.exists()
    assert locked.exists()
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING
        and "リビジョンの書き出しを削除できなかった" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert exported.exists()


def test_snapshot_store_checkout_when_pruning(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """裏の削除の最中も要求のスレッドの書き出しは待たずに戻る（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    first = run_git(root, "rev-parse", "HEAD").strip()
    second = commit_all(root, {"a.yaml": "a: 2\n"})
    snapshots = tmp_path / "snapshots"
    old = _place(_repo_dir(snapshots, root) / ("a" * 40), age_days=8)
    store = SnapshotStore(snapshots, retention_days=7)
    signal = threading.Event()
    entered = threading.Event()
    real_delete = store._delete

    def gated_delete(folder: Path) -> int | None:
        entered.set()
        signal.wait(10)
        return real_delete(folder)

    monkeypatch.setattr(store, "_delete", gated_delete)
    # 実行
    first_dir = store.checkout(root, first)
    assert entered.wait(10)
    started = time.monotonic()
    second_dir = store.checkout(root, second)
    elapsed = time.monotonic() - started
    pruning_before = store.pruning
    prune_threads = [t for t in threading.enumerate() if t.name == "project-index-revision-prune"]
    signal.set()
    _wait_pruned(store)
    # 検証
    assert elapsed < 5
    assert pruning_before is True
    assert len(prune_threads) == 1
    assert not old.exists()
    assert first_dir.exists()
    assert second_dir.exists()


def test_snapshot_store_checkout_later_when_startup_prune(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """初めての裏の書き出しの前に全ての repo の書き出しを 1 回のみ削除する（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    commit = run_git(root, "rev-parse", "HEAD").strip()
    snapshots = tmp_path / "snapshots"
    older = _place(snapshots / "repoaaaaaaaa" / ("a" * 40), age_days=2)
    newer = _place(snapshots / "repoaaaaaaaa" / ("b" * 40), age_days=1)
    _place(snapshots / "repobbbbbbbb" / ("c" * 40), age_days=8)
    store = SnapshotStore(snapshots, keep=1, retention_days=7)
    events: list[str] = []
    real_prune = store._prune
    real_checkout = store.checkout

    def recording_prune(protect: frozenset[Path]) -> None:
        events.append("prune:empty" if not protect else "prune:protect")
        real_prune(protect)

    def recording_checkout(repo_root: Path, target: str) -> Path:
        events.append("checkout")
        return real_checkout(repo_root, target)

    monkeypatch.setattr(store, "_prune", recording_prune)
    monkeypatch.setattr(store, "checkout", recording_checkout)
    # 実行
    store.checkout_later([(root, commit)]).join(timeout=30)
    store.checkout_later([(root, commit)]).join(timeout=30)
    _wait_pruned(store)
    # 検証
    assert not older.exists()
    assert newer.exists()
    assert not (snapshots / "repobbbbbbbb").exists()
    assert len(list(snapshots.glob(f"*/{commit}"))) == 1
    assert events.count("prune:empty") == 1
    assert events.index("prune:empty") < events.index("checkout")
