"""作業場所から使用できる配信元と権限。"""

import fnmatch
import os
from typing import TYPE_CHECKING

from project_index.features.access.types import Workplace
from project_index.integrations.git import worktree_heads
from project_index.shared.errors import (
    SourceNotReadableError,
    WorktreeNotMatchedError,
)
from project_index.shared.paths import match_glob, normalize_path
from project_index.shared.source_access import AccessLevel, SourceAccess

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from project_index.features.sources.registry import SourceRegistry
    from project_index.features.sources.types import ServedSource


def normalize_cwd(value: str | None) -> Path | None:
    """文字列の作業場所を正規化し、無ければ `None` にする。"""
    return normalize_path(value) if value else None


def find_worktree(source: ServedSource, path: Path) -> Path | None:
    """パスが配信元のどのワークツリーの中かを返す。"""
    # path 自身から親へ、深いほうから順に glob へ当てる
    for candidate in (path, *path.parents):
        if match_glob(candidate, source.worktree_globs):
            return candidate
    return None


def resolve_worktree_argument(source: ServedSource, worktree: str) -> Path:
    """引数の `worktree` を検証し、該当する配信元のワークツリーを返す。"""
    path = normalize_path(worktree)
    # 絶対パスでない: サーバーの作業場所のワークツリーに該当するため、解決せずに断る
    if not os.path.isabs(worktree):
        problem = "絶対パスではありません"
    # 存在しない: 親のフォルダのワークツリーに該当するため、照合せずに断る
    elif not path.exists():
        problem = "存在しません"
    # ワークツリーか、その中のパス: 該当したワークツリーを返す
    elif (found := find_worktree(source, path)) is not None:
        return found
    # クローン本体など、どのワークツリーの中でもないパス
    else:
        problem = f"{source.id} のワークツリーに該当しません"
    raise WorktreeNotMatchedError(
        message=f"worktree に指定した {worktree} は、{problem}",
        given=worktree,
        patterns=source.worktree_globs,
        next_steps=[
            f"describe(source: {source.id}) が返却する worktrees の絶対パスを指定してください"
        ],
    )


def base_of(source: ServedSource, worktree: Path | None) -> Path:
    """文書の相対パスを解くフォルダ（ワークツリーでは、リポジトリからの相対位置をつなぐ）。"""
    if worktree is None:
        return source.root
    if source.repo_root is not None and source.root.is_relative_to(source.repo_root):
        return worktree / source.root.relative_to(source.repo_root)
    return worktree


def access_of(source: ServedSource, cwd: Path | None) -> AccessLevel | None:
    """作業場所から配信元への権限を決める。"""
    if cwd is None:
        return None
    # ワークツリーの中は、配信元のフォルダにいるものとして照らす
    path = source.config_root if find_worktree(source, cwd) is not None else cwd
    if match_glob(path, source.scope_write):
        return "write"
    if match_glob(path, source.scope_read):
        return "read"
    # scope に当たらず、直コミットを呼べる作業場所なら直コミットだけ
    if committable_kinds(source, cwd):
        return "commit"
    return None


def committable_kinds(source: ServedSource, cwd: Path | None) -> frozenset[str]:
    """作業場所から直コミットできる種類を決める。"""
    settings = source.config.direct_commit
    if cwd is None or settings is None or source.direct_commit_problems:
        return frozenset()
    # 種類ごとの glob があればそれを、無ければ配信元の呼べる作業場所を照らす
    return frozenset(
        kind
        for kind in settings.kinds
        if match_glob(cwd, source.direct_commit_kinds.get(kind, source.direct_commit_scope))
    )


def write_api_committable_kinds(source: ServedSource) -> frozenset[str]:
    """作業場所を持たない書き込みの API から直コミットできる種類を決める。"""
    settings = source.config.direct_commit
    if settings is None or source.direct_commit_problems:
        return frozenset()
    return frozenset(
        kind for kind in source.direct_commit_write_api_kinds if kind in settings.kinds
    )


def commit_read_worktree(source: ServedSource, worktree: str | None, ref: str | None) -> Path:
    """権限が `commit` の作業場所から読めるワークツリーを決める。"""
    settings = source.config.direct_commit
    not_readable = SourceNotReadableError(
        message=f"{source.id} は今の作業場所からコミットするブランチのワークツリーだけを参照できます",
        next_steps=["ref と worktree を省いてください"],
    )
    if ref is not None or settings is None or source.repo_root is None:
        raise not_readable
    heads = _worktree_heads(source)
    # 省いた: 既定のブランチを指すワークツリー
    if worktree is None:
        for path, branch in heads:
            if branch == settings.branch:
                return path
        raise not_readable
    # 渡された: 既定のブランチか上書きできるブランチを指すワークツリーだけ
    wt = resolve_worktree_argument(source, worktree)
    for path, branch in heads:
        if path != wt:
            continue
        if branch == settings.branch or any(
            fnmatch.fnmatchcase(branch, pattern) for pattern in settings.branches
        ):
            return path
    raise not_readable


def _worktree_heads(source: ServedSource) -> list[tuple[Path, str]]:
    """配信元の worktrees に該当するワークツリーと、HEAD が指すブランチの組を返す。"""
    if source.repo_root is None:
        return []
    return [
        (path, branch)
        for path, branch in worktree_heads(source.repo_root)
        if find_worktree(source, path) is not None
    ]


def current_source(
    sources: Sequence[ServedSource], cwd: Path | None
) -> tuple[ServedSource, Path | None] | None:
    """作業場所を含む配信元のうち、直下が一番深いものを返す。"""
    if cwd is None:
        return None
    best: tuple[ServedSource, Path | None] | None = None
    best_depth = -1
    for source in sources:
        worktree = find_worktree(source, cwd)
        # 作業中の配信元は、ワークツリーの中ならワークツリー、それ以外は設定ファイルのフォルダで判定する
        candidate = worktree if worktree is not None else source.config_root
        if candidate != cwd and candidate not in cwd.parents:
            continue
        # 同じ深さは先の配信元を残す
        if len(candidate.parts) > best_depth:
            best, best_depth = (source, worktree), len(candidate.parts)
    return best


def available_sources(cwd: str | None, *, registry: SourceRegistry) -> list[SourceAccess]:
    """作業場所から使える配信元と権限を並べる。"""
    path = normalize_cwd(cwd)
    sources = registry.served()
    current = current_source(sources, path)
    return [
        SourceAccess(
            source_id=source.id,
            access=access,
            current=current is not None and current[0].id == source.id,
            description=source.config.description,
            when=list(source.config.when),
            direct_commit_kinds=sorted(committable_kinds(source, path)),
        )
        for source in sources
        if (access := access_of(source, path)) is not None
    ]


def outside_readable_sources(cwd: str | None, *, registry: SourceRegistry) -> list[ServedSource]:
    """作業場所の `scope` に当たらず、`outside_read` が真の配信元を並べる。"""
    path = normalize_cwd(cwd)
    return [
        source
        for source in registry.docs_served()
        if access_of(source, path) is None and source.outside_read
    ]


def describe_workplace(cwd: str | None, *, registry: SourceRegistry) -> Workplace:
    """作業場所がどの配信元のクローン本体かワークツリーかを返す。"""
    path = normalize_cwd(cwd)
    current = current_source(registry.served(), path)
    if current is None:
        return Workplace(cwd=path, source_id=None, worktree=None)
    return Workplace(cwd=path, source_id=current[0].id, worktree=current[1])
