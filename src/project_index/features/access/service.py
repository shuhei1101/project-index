"""作業場所からの権限の判定と、読み書きする場所の解決。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from project_index.features.access.types import Target
from project_index.features.access.workplace import (
    access_of,
    available_sources,
    base_of,
    commit_read_worktree,
    current_source,
    find_worktree,
    normalize_cwd,
)
from project_index.features.history.query import resolve_ref
from project_index.features.sources.source_at import load_source_at
from project_index.shared.errors import (
    InvalidArgumentError,
    SourceNotReadableError,
    SourceNotWritableError,
    TargetIsCloneError,
    Violation,
    WorktreeNotMatchedError,
)
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import ExclusionCheck, ServedSource
    from project_index.shared.source_access import AccessLevel

logger = logging.getLogger(__name__)

MULTI_SOURCE_MIN = 2
DESCRIBE_HINT = "describe() で、今の作業場所から使用できる配信元を確認してください"
OUTSIDE_HINT = "outside_scope: true を指定すると、作業範囲の外（参考）として参照できます"


def _not_readable(
    source_id: str, cwd: str | None, registry: SourceRegistry, *, guide_outside: bool = False
) -> SourceNotReadableError:
    """読めない配信元のエラーを、使える配信元を添えて作る。"""
    return SourceNotReadableError(
        message=f"{source_id} はこの作業場所（{cwd}）から参照できません",
        available=available_sources(cwd, registry=registry),
        next_steps=[DESCRIBE_HINT, *([OUTSIDE_HINT] if guide_outside else [])],
    )


def _readable_sources(
    registry: SourceRegistry,
    source: str | list[str] | None,
    cwd: str | None,
    *,
    outside_scope: bool = False,
) -> list[tuple[ServedSource, bool]]:
    """読む配信元と作業範囲の外かを決める（権限の無い配信元は断る。`*` は黙って外す）。"""
    path = normalize_cwd(cwd)
    if source is None:
        current = current_source(registry.served(), path)
        if current is None or access_of(current[0], path) is None:
            msg = "作業中の配信元"
            raise _not_readable(msg, cwd, registry)
        return [(current[0], False)]
    if source == "*":
        return [(item, False) for item in registry.served() if access_of(item, path) is not None]
    ids = [source] if isinstance(source, str) else source
    single = isinstance(source, str)
    result: list[tuple[ServedSource, bool]] = []
    for source_id in ids:
        item = registry.get_for_docs(source_id)
        if access_of(item, path) is not None:
            result.append((item, False))
            continue
        if single and item.outside_read and outside_scope:
            logger.info("作業範囲の外を読んだ（cwd: %s・配信元: %s）", cwd, source_id)
            result.append((item, True))
            continue
        raise _not_readable(source_id, cwd, registry, guide_outside=single and item.outside_read)
    return result


def resolve_read_targets(
    *,
    registry: SourceRegistry,
    source: str | list[str] | None = None,
    ref: str | None = None,
    worktree: str | None = None,
    cwd: str | None = None,
    outside_scope: bool = False,
    reload_worktree: bool = True,
) -> list[Target]:
    """MCP の `source`・`ref`・`worktree`・`cwd` から、読む配信元ごとの場所を解く。

    `reload_worktree` が `False` のときは、ワークツリーを読む場所でも配信中の配信元のまま返す。
    """
    path = normalize_cwd(cwd)
    sources = _readable_sources(registry, source, cwd, outside_scope=outside_scope)
    if len(sources) >= MULTI_SOURCE_MIN and (ref is not None or worktree is not None):
        argument = "ref" if ref is not None else "worktree"
        raise InvalidArgumentError(
            message="引数が正しくありません: 1 件",
            violations=[
                Violation(
                    path=argument,
                    rule=f"{argument} は 1 つの Git の配信元を指すときだけ指定できます",
                )
            ],
        )
    current = current_source(registry.served(), path)
    reload = registry.exclusion_check if reload_worktree else None
    targets: list[Target] = []
    for item, outside in sources:
        access = "read" if outside else access_of(item, path)
        if access is None:
            msg = "読む場所の権限が決まっていません"
            raise RuntimeError(msg)
        targets.append(_target_of(item, access, outside, ref, worktree, path, current, reload))
    return targets


def _reject_disk_arguments(item: ServedSource, **arguments: str | None) -> None:
    """disk の配信元に、リビジョン・ワークツリーを指す引数が渡されたら断る。"""
    if item.storage != "disk":
        return
    given = [name for name, value in arguments.items() if value is not None]
    if not given:
        return
    raise InvalidArgumentError(
        message=f"{item.id} は disk の配信元のため {'・'.join(given)} を指定できません",
        violations=[
            Violation(
                path=name,
                rule=f"{item.id} は disk の配信元のため {name} を指定できません",
                fix=f"{name} を省いてください（disk の配信元は登録したフォルダを読み書きします）",
            )
            for name in given
        ],
    )


def _target_of(
    item: ServedSource,
    access: AccessLevel,
    outside: bool,
    ref: str | None,
    worktree: str | None,
    path: Path | None,
    current: tuple[ServedSource, Path | None] | None,
    reload: ExclusionCheck | None,
) -> Target:
    """1 つの配信元の読む場所を決める。"""
    # 直コミットだけを呼べる作業場所は、コミットするブランチのワークツリーだけを読む
    if access == "commit":
        wt = commit_read_worktree(item, worktree, ref)
        return _worktree_target(item, wt, access, outside, reload)
    _reject_disk_arguments(item, ref=ref, worktree=worktree)
    if worktree is not None:
        wt = find_worktree(item, normalize_path(worktree))
        if wt is None:
            raise WorktreeNotMatchedError(
                message=f"{worktree} は {item.id} のワークツリーに該当しません",
                given=worktree,
                patterns=item.worktree_globs,
            )
        return _worktree_target(item, wt, access, outside, reload)
    if ref is not None:
        if not item.is_git:
            raise InvalidArgumentError(
                message="引数が正しくありません: 1 件",
                violations=[
                    Violation(
                        path="ref",
                        rule="ref は 1 つの Git の配信元を指すときだけ指定できます",
                        fix=f"{item.id} は Git の管理外なので ref を省いてください",
                    )
                ],
            )
        return _revision_target(item, ref, access, outside)
    wt = find_worktree(item, path) if path is not None else None
    if wt is not None:
        return _worktree_target(item, wt, access, outside, reload)
    if (current is not None and current[0].id == item.id) or not item.is_git:
        return Target(item, item.root, None, None, access, outside_scope=outside)
    return _revision_target(item, item.config.default_ref, access, outside)


def _worktree_target(
    item: ServedSource, wt: Path, access: AccessLevel, outside: bool, reload: ExclusionCheck | None
) -> Target:
    """ワークツリーを読む場所を、`reload`（除く条件の検査）で作り直した配信元で作る。"""
    # 再読み込みしない: 待つワークツリーを決めるだけなので、配信中の配信元のまま返す
    if reload is None:
        return Target(item, base_of(item, wt), None, wt, access, outside_scope=outside)
    # 種類と文書の行をワークツリーの設定で参照するため、配信元を再読み込みする（検証に通らなければ伝える）
    reloaded = load_source_at(item, wt, exclusion_check=reload)
    return Target(reloaded, base_of(reloaded, wt), None, wt, access, outside_scope=outside)


def _revision_target(item: ServedSource, ref: str, access: AccessLevel, outside: bool) -> Target:
    """`ref` を commit へ 1 回だけ解き、その commit を持たせた読む場所を作る。"""
    repo_root = item.repo_root or item.root
    commit = resolve_ref(repo_root, ref, date_base=item.config.default_ref).commit
    return Target(item, item.root, ref, None, access, outside_scope=outside, commit=commit)


def _write_worktree(item: ServedSource, worktree: str | None, path: Path | None) -> Path | None:
    """書くワークツリーを決める（Git 管理外の配信元は `None`）。"""
    _reject_disk_arguments(item, worktree=worktree)
    # `worktree` を渡された: そのパスがワークツリーに当たらなければ断る
    if worktree is not None:
        wt = find_worktree(item, normalize_path(worktree))
        if wt is None:
            raise WorktreeNotMatchedError(
                message=f"{worktree} は {item.id} のワークツリーに該当しません",
                given=worktree,
                patterns=item.worktree_globs,
            )
    # 渡されていない: 作業場所がワークツリーの中ならそのワークツリー
    else:
        wt = find_worktree(item, path) if path is not None else None
    # Git の配信元はワークツリーにだけ書く
    if wt is None and item.is_git:
        # 設定をワークツリーから読む配信元でも、ワークツリーの親のクローン本体を返す
        clone = item.main_root or item.repo_root or item.root
        raise TargetIsCloneError(
            message=f"{clone} はクローン本体です。worktree でワークツリーを指してください",
            clone=str(clone),
            next_steps=["worktree 引数にワークツリーのパスを指定してください"],
        )
    return wt


def resolve_write_target(
    *,
    registry: SourceRegistry,
    source: str | None = None,
    worktree: str | None = None,
    cwd: str | None = None,
    reload_worktree: bool = True,
) -> Target:
    """MCP の `source`・`worktree`・`cwd` から、書き込む場所を解く。

    `reload_worktree` が `False` のときは、ワークツリーへ書く場所でも配信中の配信元のまま返す。
    """
    path = normalize_cwd(cwd)
    if source is None:
        current = current_source(registry.served(), path)
        if current is None:
            raise SourceNotWritableError(
                message=f"この作業場所（{cwd}）に作業中の配信元がありません",
                available=available_sources(cwd, registry=registry),
                next_steps=[DESCRIBE_HINT],
            )
        item = current[0]
    else:
        item = registry.get_for_docs(source)
    if access_of(item, path) != "write":
        raise SourceNotWritableError(
            message=f"{item.id} にはこの作業場所（{cwd}）から書き込めません",
            available=available_sources(cwd, registry=registry),
            next_steps=[DESCRIBE_HINT],
        )
    wt = _write_worktree(item, worktree, path)
    if wt is not None and reload_worktree:
        # 書く: 種類・配置先をそのワークツリーの設定で参照するため、配信元を再読み込みする
        item = load_source_at(item, wt, exclusion_check=registry.exclusion_check)
    return Target(item, base_of(item, wt), None, wt, "write")
