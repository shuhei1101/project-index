"""文書のストアのキャッシュを 1 つにまとめ、台帳と上限につなぐ。"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, assert_never

from project_index.features.documents.cache_budget import CacheBudget
from project_index.features.documents.cache_ledger import CacheLedger, CacheUnit
from project_index.features.documents.dates_cache import FileDatesCache
from project_index.features.documents.file_cache import FileCache
from project_index.features.documents.parse_database import ParseDatabase
from project_index.features.documents.parse_reader import ParseReader
from project_index.features.documents.parse_store import ParseStore
from project_index.features.documents.parse_upkeep import ParseUpkeep
from project_index.features.documents.revision_cache import RevisionCache
from project_index.features.documents.revision_loads import RevisionLoads
from project_index.features.documents.schema_cache import SchemaCache
from project_index.features.documents.sqlite_rows import SqliteRowCache
from project_index.features.documents.worktree_walks import WorktreeWalks
from project_index.features.sources.row_check import take_schema_results
from project_index.features.sources.source_at import prune_source_at, source_at_counts
from project_index.shared.runtime import BYTES_PER_MB, CacheUsage, CacheUsageRow

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.shared.background import BackgroundGate


class DocumentCaches:
    """文書のストアの全てのキャッシュを持ち、大きさの上限を超えた単位を種類ごとのキャッシュから破棄する。"""

    def __init__(
        self,
        gate: BackgroundGate,
        *,
        max_bytes: int,
        parse_store: ParseStore | None = None,
        parse_store_max_bytes: int = sys.maxsize,
    ) -> None:
        self.ledger = CacheLedger()
        # 保存先の指定が無ければ、解析結果を保存しない
        self.parses = ParseReader(parse_store or ParseStore(ParseDatabase(None)), gate)
        self.upkeep = ParseUpkeep(
            self.parses.store,
            parse_store_max_bytes,
            live_rows=self.parses.live_rows,
            take_schema_results=take_schema_results,
        )
        self.budget = CacheBudget(self.ledger, max_bytes, drop=self.drop_unit, prune=self.prune)
        self.files = FileCache(gate, self.ledger, self.parses)
        self.revisions = RevisionCache(gate, self.ledger, self.parses)
        self.schemas = SchemaCache()
        self.dates = FileDatesCache(self.ledger)
        self.worktree_walks = WorktreeWalks(self.ledger)
        self.revision_loads = RevisionLoads(self.ledger)
        # SQLite の表の行のキャッシュ（配信元の ID をキーに含み、ワークツリー・リビジョンごとに分けない）
        self.sqlite_rows = SqliteRowCache(self.ledger)

    def use(self, target: Target) -> None:
        """読んだ文書の単位を最後に使用したものにし、上限を超えていれば破棄する。"""
        source = target.source
        self.ledger.use(
            CacheUnit(kind="worktree", source=source.id, root=target.base)
            if target.ref is None
            else CacheUnit(kind="revision", source=source.id, root=source.repo_root or source.root)
        )
        self.budget.enforce()

    def usage(self) -> CacheUsage:
        """キャッシュの大きさの合計・補正した上限・種類と配信元ごとの内訳を返却する。"""
        rows = self.ledger.rows()
        # 大きさを見積もらない種類: 件数のみ
        rows.extend(
            CacheUsageRow(kind="source_config", source=source, entries=entries, mb=None)
            for source, entries in sorted(source_at_counts().items())
        )
        schemas = self.schemas.count()
        if schemas:
            rows.append(CacheUsageRow(kind="schema", source=None, entries=schemas, mb=None))
        return CacheUsage(
            total_mb=self.ledger.total / BYTES_PER_MB,
            limit_mb=self.budget.limit / BYTES_PER_MB,
            rows=rows,
        )

    def invalidate(self, paths: set[Path]) -> None:
        """書き込んだファイルのキャッシュを捨てる。"""
        self.files.invalidate(paths)
        self.schemas.invalidate(paths)

    def clear(self) -> None:
        """commit で内容が決まるものを除く、全てのキャッシュを捨てる。"""
        self.files.clear()
        self.schemas.clear()
        self.dates.clear()
        self.worktree_walks.clear()

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元の分を残し、ほかの配信元のキャッシュを捨てる（内容をキーか照合で区別するものは残す）。"""
        self.files.retain_sources(kept)
        self.schemas.retain_sources(kept)
        self.worktree_walks.retain_sources(kept)

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの単位を保持している全てのキャッシュから破棄し、合計から減ったバイト数を返却する。"""
        match unit.kind:
            case "worktree":
                return self.files.drop_unit(unit) + self.worktree_walks.drop_unit(unit)
            case "revision":
                return self.revision_loads.drop_unit(unit) + self.revisions.drop_unit(unit)
            case "dates":
                return self.dates.drop_unit(unit)
            case "sqlite":
                return self.sqlite_rows.drop_unit(unit)
            case _:
                assert_never(unit.kind)

    def prune(self) -> None:
        """文書を保持していない commit のスキーマと、無くなった作業場所の配信元の設定を削除する。"""
        self.schemas.prune(self.revision_loads.held_commits())
        prune_source_at()
