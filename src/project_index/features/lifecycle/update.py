"""クローンの更新と、移し替えの要否の確かめ。"""

from __future__ import annotations

import logging
import shutil
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.lifecycle.types import (
    MDMARK_PACKAGE,
    MdmarkReinstallResult,
    UpdateResult,
)
from project_index.shared.child_process import ScriptError, ScriptFailedError, run_script
from project_index.shared.errors import RestartInProgressError, UpdateFailedError
from project_index.shared.timeouts import timeout_limit
from project_index.shared.version import RUNNING_VERSION

if TYPE_CHECKING:
    from project_index.features.lifecycle.control import RestartControl
    from project_index.shared.timeouts import TimeoutName

logger = logging.getLogger(__name__)

STDERR_TAIL_CHARS = 500
# バージョンを取得できなかった CLI の、理由での表記
VERSION_UNAVAILABLE = "取得できません"


def _run(argv: list[str], *, cwd: Path, limit_name: TimeoutName) -> str:
    """更新のコマンドを実行して標準出力を返却し、失敗をログに残す。"""
    try:
        return _run_tool(argv, cwd=cwd, limit_name=limit_name)
    except UpdateFailedError as error:
        logger.error("更新のコマンドが失敗した（%s）", error.message)  # noqa: TRY400
        raise


def _run_tool(argv: list[str], *, cwd: Path, limit_name: TimeoutName) -> str:
    """コマンドを実行し、失敗を `UpdateFailedError` に変換する。"""
    command = " ".join(argv)
    seconds, key = timeout_limit(limit_name)
    try:
        return run_script(argv, cwd=cwd, timeout_sec=seconds, limit_key=key).stdout
    except ScriptFailedError as error:
        # 終了コードが 0 以外: 原因の行が残るように、標準エラーの末尾を理由に入れる
        tail = error.stderr[-STDERR_TAIL_CHARS:]
        raise UpdateFailedError(
            message=f"{command}: 終了コード {error.exit_code}\n{tail}",
            command=argv,
            stderr=error.stderr,
        ) from error
    except (ScriptError, OSError) as error:
        # コマンドが無い・打ち切り・実行の権限が無い
        raise UpdateFailedError(message=f"{command}: {error}", command=argv) from error


def _mdmark_version(path: Path, *, cwd: Path) -> str | None:
    """mdmark の CLI の `--version` の出力を返却する（取得できなければ `None`）。"""
    try:
        return _run_tool([str(path), "--version"], cwd=cwd, limit_name="update_check_sec").strip()
    except UpdateFailedError as error:
        # `--version` を持たない v0.13.0 以前の CLI か、起動できない CLI
        logger.warning("mdmark のバージョンを取得できない（%s・%s）", path, error.message)
        return None


def _find_mdmark_mismatch(*, cwd: Path) -> str | None:
    """`PATH` で使用される mdmark の CLI が、npm グローバル配置先の CLI と違えば理由を返却する。"""
    prefix = _run_tool(["npm", "prefix", "-g"], cwd=cwd, limit_name="update_check_sec")
    installed = Path(prefix.strip()) / "bin" / "mdmark"
    found = shutil.which("mdmark")
    # 入れ直した後に PATH から見つからない
    if found is None:
        return f"入れ直した mdmark（{installed}）が PATH に見つかりません"
    used = Path(found)
    # 同じファイル: `--version` を持たない CLI があるため、バージョンは比べない
    if used.resolve() == installed.resolve():
        return None
    used_version = _mdmark_version(used, cwd=cwd)
    installed_version = _mdmark_version(installed, cwd=cwd)
    # 違うファイルでも、取得できたバージョンが一致すれば同じ CLI とみなす
    if used_version is not None and used_version == installed_version:
        return None
    return (
        f"PATH で使用される mdmark（{used}・{used_version or VERSION_UNAVAILABLE}）が、"
        f"入れ直した mdmark（{installed}・{installed_version or VERSION_UNAVAILABLE}）と違います"
    )


def _reinstall_mdmark(mdmark_ref: str, *, cwd: Path) -> MdmarkReinstallResult | None:
    """`PATH` に mdmark の CLI があれば `npm install -g` で入れ直し、使用される CLI が更新されたかを確認する。"""
    if shutil.which("mdmark") is None:
        return None
    argv = ["npm", "install", "-g", f"{MDMARK_PACKAGE}/{mdmark_ref}"]
    logger.info("mdmark の CLI を入れ直す（%s）", mdmark_ref)
    try:
        _run_tool(argv, cwd=cwd, limit_name="update_command_sec")
        error = _find_mdmark_mismatch(cwd=cwd)
    except UpdateFailedError as failure:
        # 入れ直しに失敗しても更新は続ける
        error = failure.message
    if error is not None:
        logger.warning("mdmark の CLI を入れ直せなかった（%s）", error)
    return MdmarkReinstallResult(ref=mdmark_ref, reinstalled=error is None, error=error)


def update_clone(clone: Path, *, control: RestartControl, mdmark_ref: str) -> UpdateResult:
    """クローンを更新し、移し替えが要らなければ再起動を要求する。"""
    # 他の更新が進んでいるか、再起動を要求済みなら断る
    if not control.update_lock.acquire(blocking=False):
        raise RestartInProgressError(message="再起動か更新の途中です")
    try:
        if control.requested:
            raise RestartInProgressError(message="再起動か更新の途中です")
        return _update(clone, control, mdmark_ref)
    finally:
        control.update_lock.release()


def _update(clone: Path, control: RestartControl, mdmark_ref: str) -> UpdateResult:
    """更新の本体（`update_lock` を取った中で呼ぶ）。"""
    previous_version = RUNNING_VERSION
    previous_commit = control.running_commit
    before = _run(["git", "rev-parse", "HEAD"], cwd=clone, limit_name="git_sec").strip()
    logger.info("クローンを更新する（%s）", clone)
    _run(["git", "pull", "--ff-only"], cwd=clone, limit_name="update_command_sec")
    commit = _run(["git", "rev-parse", "HEAD"], cwd=clone, limit_name="git_sec").strip()
    updated = before != commit
    # 起動した commit が分かれば、クローンの HEAD と違うかで起動し直すかを決める
    needs_restart = commit != previous_commit if previous_commit is not None else updated
    if not needs_restart:
        return UpdateResult(
            previous_version=previous_version,
            version=previous_version,
            updated=updated,
            migration_needed=False,
            restarting=False,
            previous_commit=previous_commit,
            commit=commit,
            mdmark=_reinstall_mdmark(mdmark_ref, cwd=clone),
        )
    if not updated:
        logger.info(
            "取り込む commit は無いが、動いているプロセスの commit と違うため起動し直す（%s・%s）",
            previous_commit,
            commit,
        )
    _run(["uv", "sync"], cwd=clone, limit_name="update_command_sec")
    with (clone / "pyproject.toml").open("rb") as file:
        version = str(tomllib.load(file)["project"]["version"])
    # 新しいコードで移し替えの要否を確かめる
    python = clone / ".venv" / "bin" / "python"
    plan = _run(
        [str(python), "-m", "project_index", "migrate", "--plan"],
        cwd=clone,
        limit_name="update_command_sec",
    )
    migration_needed = bool(plan.strip())
    mdmark = _reinstall_mdmark(mdmark_ref, cwd=clone)
    if migration_needed:
        # 移し替えが要るときは、利用者が移し替えてから再起動する
        logger.warning("移し替えが要るため再起動しない（%s）", version)
    else:
        control.request()
    return UpdateResult(
        previous_version=previous_version,
        version=version,
        updated=updated,
        migration_needed=migration_needed,
        restarting=not migration_needed,
        previous_commit=previous_commit,
        commit=commit,
        mdmark=mdmark,
    )
