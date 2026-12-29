"""配信中の配信元の設定を、作業ツリーかワークツリーの同じ場所から再読み込みする処理とそのキャッシュ。"""

from __future__ import annotations

import dataclasses
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.sources.assemble import assemble_source
from project_index.features.sources.direct_commit_config import direct_commit_checks
from project_index.features.sources.temporary import REREAD_NOTE
from project_index.features.sources.types import ServedSource
from project_index.integrations.git import is_ignored
from project_index.shared.errors import ValidationFailedError
from project_index.shared.files import file_stamp

if TYPE_CHECKING:
    from project_index.features.sources.types import ExclusionCheck

__all__ = ["load_source_at", "prune_source_at", "source_at_counts"]


@dataclass(frozen=True)
class _SourceAtEntry:
    """作業場所の配信元の読み込みのキャッシュの 1 件。"""

    # 作り直しの元にした配信中の配信元（`reload` で作り直されたら別のオブジェクトになる）
    base: ServedSource
    # 見張るファイルと、作ったときの `mtime_ns`・`size`（ファイルが無ければ `None`）
    stamps: tuple[tuple[Path, tuple[int, int] | None], ...]
    served: ServedSource


# 配信元の ID と読む場所ごとの、作業場所の配信元の読み込みの結果
_SOURCE_AT_CACHE: dict[tuple[str, Path], _SourceAtEntry] = {}
_SOURCE_AT_LOCK = threading.Lock()


def _config_files_at(source: ServedSource, root: Path) -> tuple[list[Path], list[Path]]:
    """`root` の下の設定のファイルと、クローン本体へ切り替えた設定の `root` の側のパスを返す。"""
    base = source.repo_root or source.root
    files: list[Path] = []
    switched: list[Path] = []
    for file in source.config_files:
        try:
            target = root / file.relative_to(base)
        except ValueError:
            # 配信元のリポジトリの外のファイルはそのまま使う
            files.append(file)
            continue
        # 無視されている設定はワークツリーに無いので、クローン本体のファイルを使う
        if not target.is_file() and source.repo_root and is_ignored(file, source.repo_root):
            files.append(file)
            # 後から `root` の側に置かれたら作り直すため、`root` の側のパスも見張る
            switched.append(target)
            continue
        files.append(target)
    return files, switched


def _cached_source_at(source: ServedSource, root: Path) -> ServedSource | None:
    """見張るファイルが変わっていなければ、前回作った配信元を返す。"""
    with _SOURCE_AT_LOCK:
        entry = _SOURCE_AT_CACHE.get((source.id, root))
    # 前回が無いか、元の配信元が作り直されていれば使わない
    if entry is None or entry.base is not source:
        return None
    # 見張るファイルのどれかが変わっていれば使わない
    if any(file_stamp(path) != stamp for path, stamp in entry.stamps):
        return None
    return entry.served


def load_source_at(
    source: ServedSource, root: Path, *, exclusion_check: ExclusionCheck
) -> ServedSource:
    """配信中の配信元の設定を、作業ツリーかワークツリーの同じ場所から再読み込みする。"""
    cached = _cached_source_at(source, root)
    if cached is not None:
        return cached
    base = source.repo_root or source.root
    files, switched = _config_files_at(source, root)
    # 設定ファイルのフォルダを、作業ツリー・ワークツリーの同じ場所に置き換える
    config_root = source.config_root
    relative_root = config_root.relative_to(base) if config_root.is_relative_to(base) else Path()
    served, _, violations = assemble_source(
        files,
        source_id=source.id,
        scope_read=source.scope_read,
        scope_write=source.scope_write,
        outside_read=source.outside_read,
        root_override=root / relative_root,
        exclusion_check=exclusion_check,
        temporary_note=REREAD_NOTE,
    )
    if violations or served is None:
        raise ValidationFailedError(
            message="; ".join(f"{source.id}: {v.path}: {v.rule}" for v in violations),
            violations=violations,
        )
    # 直コミットの作業場所は端末の設定の行から引き継ぎ、断る違反は読み直した設定で求め直す
    served = dataclasses.replace(
        served,
        direct_commit_scope=source.direct_commit_scope,
        direct_commit_kinds=source.direct_commit_kinds,
        direct_commit_write_api_kinds=source.direct_commit_write_api_kinds,
        direct_commit_write_api_config=(
            source.direct_commit_write_api_config
            and served.config.direct_commit is not None
            and served.config.direct_commit.config
        ),
        direct_commit_on_conflict=source.direct_commit_on_conflict,
        direct_commit_problems=direct_commit_checks(served.config, worktree_branches=set())[0],
    )
    # 一時的な失敗で行を除外した: キャッシュせず、次の要求で再度読み込む
    if served.retry_reason is not None:
        return served
    # 設定のファイル・切り替えたパス・作った配信元が読んだスキーマのファイルを見張る
    schema_files = [
        served.config_root / row.schema_path
        for row in served.config.documents
        if isinstance(row.schema_path, str)
    ]
    watched = [*files, *switched, *schema_files]
    entry = _SourceAtEntry(
        base=source,
        stamps=tuple((path, file_stamp(path)) for path in watched),
        served=served,
    )
    with _SOURCE_AT_LOCK:
        _SOURCE_AT_CACHE[(source.id, root)] = entry
    return served


def prune_source_at() -> None:
    """フォルダが無くなった作業場所の配信元を、キャッシュから捨てる。"""
    with _SOURCE_AT_LOCK:
        roots = {root for _, root in _SOURCE_AT_CACHE}
    missing = {root for root in roots if not root.is_dir()}
    with _SOURCE_AT_LOCK:
        for key in [key for key in _SOURCE_AT_CACHE if key[1] in missing]:
            del _SOURCE_AT_CACHE[key]


def source_at_counts() -> dict[str, int]:
    """キャッシュしている作業場所の配信元の数を、配信元ごとに返却する。"""
    with _SOURCE_AT_LOCK:
        return dict(Counter(source_id for source_id, _ in _SOURCE_AT_CACHE))
