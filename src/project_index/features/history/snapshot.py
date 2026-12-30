"""リビジョンの書き出し。"""

import hashlib
import io
import logging
import os
import shutil
import tarfile
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.integrations.git import GitError, run_git
from project_index.shared.background import BackgroundGate
from project_index.shared.errors import RevisionExportTimeoutError
from project_index.shared.timeouts import limit_text, timeout_limit
from project_index.shared.use_order import UseOrder

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

# 1 日の秒数（期限の日数を秒にする）
_DAY_SEC = 24 * 60 * 60
# 書き出しの途中のフォルダの名前の末尾
_TEMP_SUFFIX = ".tmp"

# repo のフォルダ → （commit のフォルダの並び, 書き出しの途中のフォルダの並び）
type _Repos = dict[Path, tuple[list[Path], list[Path]]]

__all__ = ["SnapshotStore", "run_git"]


class SnapshotStore:
    """commit のファイルを `state_dir` の下に書き出し、同じ commit は書き出したフォルダを返す。"""

    def __init__(
        self,
        dir: Path,
        *,
        keep: int | None = None,
        max_bytes: int | None = None,
        retention_days: int | None = None,
        gate: BackgroundGate | None = None,
    ) -> None:
        self.dir = dir
        # repo ごとに残す書き出しの数・全体の容量（バイト）・最後に使用してからの日数の上限（None は判定しない）
        self.keep = keep
        self.max_bytes = max_bytes
        self.retention_days = retention_days
        # 裏の書き出しを、要求の応答中は commit 1 件ごとに休ませる関所
        self.gate = gate if gate is not None else BackgroundGate()
        self._locks: dict[Path, threading.Lock] = {}
        self._guard = threading.Lock()
        # 裏の書き出しの開始が起こして終えていないスレッドの数
        self._background = 0
        # 書き出しのフォルダをこのプロセスで使用した順（削除する順を決める）
        self._order = UseOrder()
        # commit のフォルダごとの大きさ（書き出したフォルダは書き換わらないので数え直さない）
        self._sizes: dict[Path, int] = {}
        # 書き出しの削除を同時に 1 つにする
        self._prune_guard = threading.Lock()
        # 初めての裏の書き出しの前に全ての repo の削除をまだ行っていないか（_guard で読み書きする）
        self._startup_prune = True
        # 裏の削除を予約した書き出しのフォルダと、裏の削除のスレッドが動いているか（_guard で読み書きする）
        self._prune_protect: set[Path] = set()
        self._pruning = False

    @property
    def exporting(self) -> bool:
        """裏の書き出しが終わっていないかを返す。"""
        with self._guard:
            return self._background > 0

    @property
    def pruning(self) -> bool:
        """裏の削除が終わっていないかを返却する。"""
        with self._guard:
            return self._pruning

    @property
    def _limited(self) -> bool:
        """上限が 1 つでも指定されているかを返却する。"""
        return any(value is not None for value in (self.keep, self.max_bytes, self.retention_days))

    def checkout_later(self, targets: list[tuple[Path, str]]) -> threading.Thread:
        """渡した commit を裏のスレッドで順に書き出し、待たずに戻る。"""
        with self._guard:
            self._background += 1

        def work() -> None:
            try:
                # commit 1 件ごとに、要求の応答中は関所で休みを挟む
                with self.gate.background():
                    # このプロセスで初めての裏の書き出しの前に、全ての repo の書き出しを 1 回削除する
                    if self._take_startup_prune():
                        self._prune(frozenset())
                    for repo_root, commit in targets:
                        self._checkout_unit(repo_root, commit)
            finally:
                with self._guard:
                    self._background -= 1

        thread = threading.Thread(target=work, name="project-index-revision-export", daemon=True)
        thread.start()
        return thread

    def _take_startup_prune(self) -> bool:
        """起動時の削除をまだ行っておらず上限があれば、行ったことにして `True` を返却する。"""
        with self._guard:
            if not self._startup_prune:
                return False
            self._startup_prune = False
        return self._limited

    def _checkout_unit(self, repo_root: Path, commit: str) -> None:
        """裏の処理の 1 件として commit を書き出し、止まった書き出しはログに残して戻る。"""
        with self.gate.unit():
            try:
                self.checkout(repo_root, commit)
            except (RevisionExportTimeoutError, GitError) as error:
                # 止めた commit は次の要求が書き出し直すので、ログに残して次へ進む
                logger.warning(
                    "裏のリビジョンの書き出しを止めた（%s・%s・%s）",
                    repo_root,
                    commit,
                    error,
                )

    def _lock_for(self, target: Path) -> threading.Lock:
        """commit ごとの排他を引く（無ければ作る）。"""
        with self._guard:
            return self._locks.setdefault(target, threading.Lock())

    def checkout(self, repo_root: Path, commit: str) -> Path:
        """commit のファイルを書き出したフォルダを返す。"""
        repo_dir = self.dir / hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:12]
        target = repo_dir / commit
        if target.is_dir():
            os.utime(target)
            self._order.touch(target)
            return target
        with self._lock_for(target):
            # 排他を待つ間に、他のスレッドが書き出したかもしれない
            if target.is_dir():
                os.utime(target)
                self._order.touch(target)
                return target
            temp = repo_dir / f"{commit}.tmp"
            shutil.rmtree(temp, ignore_errors=True)
            temp.mkdir(parents=True)
            archive_sec, archive_key = timeout_limit("git_archive_sec")
            try:
                data = run_git(
                    ["archive", "--format=tar", commit],
                    cwd=repo_root,
                    binary=True,
                    timeout=archive_sec,
                    limit_key=archive_key,
                )
                if not isinstance(data, bytes):
                    msg = "git archive の出力がバイト列ではありません"
                    raise RuntimeError(msg)
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    archive.extractall(temp, filter="data")
            except GitError as error:
                shutil.rmtree(temp, ignore_errors=True)
                # 待ち時間の上限を超えたときは、止めた処理と理由を持つエラーにして送る
                if error.timed_out:
                    raise RevisionExportTimeoutError(
                        message=(
                            f"リビジョンの書き出し（{commit}）が"
                            f"上限（{limit_text(error.limit_sec, error.limit_key)}）を"
                            "超えたため止めました"
                        ),
                        next_steps=["時間を空けて同じ呼び出しを再実行してください"],
                        commit=commit,
                        limit_sec=error.limit_sec,
                        limit_key=error.limit_key,
                    ) from error
                raise
            temp.rename(target)
            os.utime(target)
            self._order.touch(target)
            logger.info(
                "リビジョンを書き出した（%s・%s・%s ファイル）",
                repo_root,
                commit,
                sum(1 for item in target.rglob("*") if item.is_file()),
            )
            # 削除は裏のスレッドに任せ、要求のスレッドは待たない
            self._prune_later(target)
        return target

    def _prune_later(self, target: Path) -> None:
        """書き出したフォルダを残す裏の削除を予約し、待たずに戻る。"""
        # 大きさの集計は、フォルダ 241 個・14.2 GiB で 12.3 秒かかった実測があるため、要求のスレッドから呼ばない
        if not self._limited:
            return
        with self._guard:
            self._prune_protect.add(target)
            # 裏の削除が動いている: 残った予約を次の 1 回にまとめて取り出してもらう
            if self._pruning:
                return
            self._pruning = True

        def work() -> None:
            try:
                with self.gate.background():
                    while True:
                        with self._guard:
                            protect = frozenset(self._prune_protect)
                            self._prune_protect.clear()
                            # 予約が残っていない: 裏の削除を終える
                            if not protect:
                                self._pruning = False
                                return
                        self._prune(protect)
            finally:
                with self._guard:
                    self._pruning = False

        thread = threading.Thread(target=work, name="project-index-revision-prune", daemon=True)
        thread.start()

    def _prune(self, protect: frozenset[Path]) -> None:
        """件数・期限・容量の上限を超えた書き出しと、書き出しの無くなった repo のフォルダを削除する。"""
        with self._prune_guard:
            if not self.dir.is_dir():
                return
            repos = _collect(self.dir)
            tally = _Tally()
            # 件数 → 期限 → 書き出しの無くなった repo のフォルダ → 容量の順に判定する
            if self.keep is not None:
                self._prune_over_keep(repos, protect, self.keep, tally)
            if self.retention_days is not None:
                self._prune_expired(repos, protect, self.retention_days, tally)
            tally.deleted += self._remove_empty_repos(repos)
            if self.max_bytes is not None:
                self._prune_over_capacity(repos, protect, self.max_bytes, tally)
                tally.deleted += self._remove_empty_repos(repos)
            if tally.deleted:
                logger.info(
                    "リビジョンの書き出しを削除した（%s フォルダ・%s バイト）",
                    tally.deleted,
                    tally.freed,
                    extra={"deleted": tally.deleted, "freed_bytes": tally.freed},
                )

    def _remove_one(self, folder: Path, tally: _Tally) -> bool:
        """フォルダ 1 つを裏の処理の 1 件として削除し、削除できたかを返却する。"""
        with self.gate.unit():
            size = self._delete(folder)
        # 削除できなかった: 数えずに残す
        if size is None:
            return False
        tally.deleted += 1
        tally.freed += size
        return True

    def _prune_over_keep(
        self, repos: _Repos, protect: frozenset[Path], keep: int, tally: _Tally
    ) -> None:
        """repo ごとに、残す書き出し以外を使用した順の古いものから `keep` を超えた数だけ削除する。"""
        for commits, _ in repos.values():
            excess = len(commits) - keep
            if excess <= 0:
                continue
            for folder in self._order.oldest_first(c for c in commits if c not in protect)[:excess]:
                if self._remove_one(folder, tally):
                    commits.remove(folder)

    def _prune_expired(
        self, repos: _Repos, protect: frozenset[Path], retention_days: int, tally: _Tally
    ) -> None:
        """更新日時が期限より前の commit のフォルダと書き出しの途中のフォルダを削除する。"""
        limit = time.time() - retention_days * _DAY_SEC
        for commits, temps in repos.values():
            for group in (commits, temps):
                for folder in [f for f in group if f not in protect and _mtime(f) < limit]:
                    if self._remove_one(folder, tally):
                        group.remove(folder)

    def _prune_over_capacity(
        self, repos: _Repos, protect: frozenset[Path], max_bytes: int, tally: _Tally
    ) -> None:
        """合計が `max_bytes` を超えていれば、使用した順の古い commit のフォルダから上限以下になるまで削除する。"""
        sizes = self._measure(repos)
        total = sum(sizes.values())
        # 書き出しの途中のフォルダは合計に数えるが削除しない
        candidates = [c for commits, _ in repos.values() for c in commits if c not in protect]
        for folder in self._order.oldest_first(candidates):
            if total <= max_bytes:
                return
            if not self._remove_one(folder, tally):
                continue
            total -= sizes[folder]
            repos[folder.parent][0].remove(folder)

    def _measure(self, repos: _Repos) -> dict[Path, int]:
        """commit のフォルダと書き出しの途中のフォルダの大きさを、フォルダ 1 つずつ裏の処理の 1 件として数える。"""
        sizes: dict[Path, int] = {}
        for folder in [f for commits, temps in repos.values() for f in (*commits, *temps)]:
            with self.gate.unit():
                sizes[folder] = self._size_of(folder)
        return sizes

    def _remove_empty_repos(self, repos: _Repos) -> int:
        """書き出しの無くなった repo のフォルダを削除し、削除した数を返却する。"""
        removed = 0
        for repo_dir, (commits, temps) in list(repos.items()):
            if commits or temps:
                continue
            # 中に書き出し以外の物が残っていれば削除しない
            try:
                repo_dir.rmdir()
            except OSError:
                continue
            del repos[repo_dir]
            removed += 1
        return removed

    def _delete(self, folder: Path) -> int | None:
        """書き出しのフォルダを削除し、解放したバイト数を返却する。"""
        size = self._size_of(folder)
        try:
            shutil.rmtree(folder)
        except OSError as error:
            logger.warning("リビジョンの書き出しを削除できなかった（%s・%s）", folder, error)
            return None
        self._order.forget(folder)
        self._sizes.pop(folder, None)
        return size

    def _size_of(self, folder: Path) -> int:
        """フォルダの中のファイルの大きさの合計を返却する。"""
        cached = self._sizes.get(folder)
        if cached is not None:
            return cached
        total = 0
        for current, _, names in os.walk(folder):
            for name in names:
                # たどる間に消えたファイルは数えない
                try:
                    total += os.lstat(os.path.join(current, name)).st_size
                except OSError:
                    continue
        # 書き出しの途中のフォルダは大きさが変わるため覚えない
        if not folder.name.endswith(_TEMP_SUFFIX):
            self._sizes[folder] = total
        return total


@dataclass(slots=True, kw_only=True)
class _Tally:
    """書き出しの削除で、削除したフォルダの数と解放したバイト数を数える。"""

    deleted: int = 0
    freed: int = 0


def _collect(dir: Path) -> _Repos:
    """repo のフォルダごとに、commit のフォルダと書き出しの途中のフォルダを集めて返却する。"""
    repos: _Repos = {}
    for repo_dir in dir.iterdir():
        if not repo_dir.is_dir():
            continue
        commits: list[Path] = []
        temps: list[Path] = []
        for item in repo_dir.iterdir():
            if not item.is_dir():
                continue
            (temps if item.name.endswith(_TEMP_SUFFIX) else commits).append(item)
        repos[repo_dir] = (commits, temps)
    return repos


def _mtime(path: Path) -> float:
    """パスの更新日時を返却する（取れなければ今の時刻にして削除しない）。"""
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time()
