"""条件に当たった文書と、その無作為の並び・この会話で返却済みの文書の除外。"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from project_index.features.access.types import Target
from project_index.features.documents.types import Document
from project_index.shared.errors import InvalidArgumentError, Violation
from project_index.shared.hashing import value_hash

if TYPE_CHECKING:
    from project_index.features.seen.store import SeenStore
    from project_index.features.seen.types import SessionKey

__all__ = [
    "SEED_BOUND",
    "Hit",
    "SeenExclusion",
    "exclude_seen",
    "make_seed",
    "random_order",
    "seen_excluded_note",
]


@dataclass(frozen=True)
class Hit:
    """条件に当たった文書と、読んだ場所。"""

    target: Target
    document: Document
    source_index: int
    # `@matches`（本文の条件に当たった本文の全文の行の数）。使わない呼び出しでは 0
    matches: int = 0
    # `search_exclude` に該当するか（`include_excluded` の呼び出しで返すときに使う）
    excluded: bool = False


SEED_BOUND = 2**32


def random_order(hits: list[Hit], seed: int) -> list[Hit]:
    """種と文書の配信元の ID・ID のハッシュの昇順に並べる（同じ値は配信元の ID・ID の昇順）。"""

    def key(hit: Hit) -> tuple[str, str, str]:
        source_id = hit.target.source.id
        text = f"{seed}\n{source_id}\n{hit.document.id}"
        return (hashlib.sha256(text.encode("utf-8")).hexdigest(), source_id, hit.document.id)

    return sorted(hits, key=key)


def make_seed() -> int:
    """種を作る。"""
    return secrets.randbelow(SEED_BOUND)


def seen_excluded_note(count: int) -> str:
    """この会話で本文を返却済みとして除いた件数の知らせを作る。"""
    return f"この会話で本文を返却済みの {count} 件を除きました。exclude_seen を省くと除かずに取得できます"


@dataclass(frozen=True)
class SeenExclusion:
    """返却済みの除外の結果。"""

    hits: list[Hit]
    count: int
    # 1 ページ目の時刻 T0（ISO 8601）と、除いた文書の集まりのハッシュ
    since: str
    digest: str


def exclude_seen(
    hits: list[Hit],
    seen: SeenStore,
    key: SessionKey,
    targets: list[Target],
    extras: dict[str, int | str] | None,
) -> SeenExclusion:
    """この会話で同じバージョンの本文を返却済みの文書を除く。"""
    # 続きの取得は 1 ページ目の時刻より前の記録だけで除き、1 ページ目は記録を参照する前の時刻を取る
    if extras is None:
        since = datetime.now(UTC).isoformat()
        before = None
    else:
        since = str(extras.get("t", ""))
        before = datetime.fromisoformat(since) if since else None
    excluded: set[tuple[str, str]] = set()
    for target in targets:
        source_id = target.source.id
        versions = {
            hit.document.id: hit.document.version
            for hit in hits
            if hit.target.source.id == source_id
        }
        returned = seen.returned(key, source_id, "body", versions, before=before)
        excluded.update((source_id, document_id) for document_id in returned)
    digest = value_hash(sorted(excluded))
    # 続きの取得までに除いた文書をもう一度返却すると集まりが変わるため、続きを返さない
    if extras is not None and extras.get("h") != digest:
        raise InvalidArgumentError(
            message="引数が正しくありません: 1 件",
            violations=[
                Violation(
                    path="cursor",
                    rule="返却済みの除外で除いた文書が 1 ページ目と変わりました",
                    fix="cursor を省いて 1 ページ目から再取得してください",
                )
            ],
        )
    kept = [hit for hit in hits if (hit.target.source.id, hit.document.id) not in excluded]
    return SeenExclusion(hits=kept, count=len(excluded), since=since, digest=digest)
