"""リビジョンを丸ごと読み込んだ結果と、文書のページの索引のキャッシュ。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from project_index.features.documents.cache_ledger import CacheUnit
from project_index.features.documents.pages import page_path
from project_index.features.documents.types import Document, LoadResult
from project_index.shared.lru import LruDict

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.documents.cache_ledger import CacheLedger


# 配信元ごとに保持するリビジョンの読み込みの結果の数（超えたら最も前に使用したものから捨てる）
REVISION_LOAD_KEEP = 4


@dataclass(slots=True, frozen=True)
class RevisionLoad:
    """リビジョンの読み込みの結果と、文書のページの索引。"""

    result: LoadResult
    # 文書のページのパス → 文書
    pages: dict[str, Document]
    # 文書のファイルのパスと本文のファイルのパス → 文書
    files: dict[str, Document]
    # (文書のファイルのパスか本文のファイルのパス, 文書の ID) → 文書
    file_ids: dict[tuple[str, str], Document]

    def find_page(self, page: str, *, doc_id: str | None = None) -> Document | None:
        """文書のページの索引で、文書のページのパスに該当する文書を引く（無ければ `None`）。"""
        # 文書の ID を指した: (パス, ID) で引く
        if doc_id is not None:
            return self.file_ids.get((page, doc_id))
        # 文書のページのパス、無ければ文書のファイルか本文のファイルのパスで引く
        return self.pages.get(page) or self.files.get(page)


class RevisionLoads:
    """配信元ごとに、commit と行の定義のハッシュの並びごとの読み込みの結果を持つ。"""

    def __init__(self, ledger: CacheLedger) -> None:
        self.ledger = ledger
        self._lock = threading.Lock()
        # (`repo_root`, 配信元の ID) → (commit, 行の定義のハッシュの並び) → 読み込みの結果
        self._revision_loads: dict[
            tuple[Path, str], LruDict[tuple[str, tuple[str, ...]], RevisionLoad]
        ] = {}

    def get(
        self,
        group: tuple[Path, str],
        key: tuple[str, tuple[str, ...]],
        load: Callable[[], LoadResult],
    ) -> RevisionLoad:
        """保持した読み込みの結果を返却し、無ければ `load` で読み込んで保持する。"""
        with self._lock:
            loads = self._revision_loads.get(group)
            cached = None if loads is None else loads.get(key)
        if cached is not None:
            return cached
        result = load()
        unit = CacheUnit(kind="revision", source=group[1], root=group[0])
        with self._lock:
            documents = self.ledger.hold(unit, result.documents)
            loaded = _revision_load(replace(result, documents=documents))
            loads = self._revision_loads.setdefault(group, LruDict(keep=REVISION_LOAD_KEEP))
            # ほかのスレッドが先に入れた同じキーの結果と、上限を超えて捨てた commit の結果の文書を解放する
            earlier = loads.pop(key)
            dropped = [value for _, value in loads.put(key, loaded)]
            for value in dropped if earlier is None else [earlier, *dropped]:
                self.ledger.release(unit, value.result.documents)
        return loaded

    def peek(
        self, group: tuple[Path, str], key: tuple[str, tuple[str, ...]]
    ) -> RevisionLoad | None:
        """保持したリビジョンの読み込みの結果を、読み込まずに返却する（無ければ `None`）。"""
        with self._lock:
            loads = self._revision_loads.get(group)
            return None if loads is None else loads.get(key)

    def drop_unit(self, unit: CacheUnit) -> int:
        """1 つの配信元の読み込みの結果を全て捨て、合計から減ったバイト数を返却する。"""
        with self._lock:
            loads = self._revision_loads.pop((unit.root, unit.source), None)
            if loads is None:
                return 0
            return sum(self.ledger.release(unit, load.result.documents) for load in loads.values())

    def held_commits(self) -> set[tuple[Path, str]]:
        """読み込みの結果を保持している (`repo_root`, commit) の集合を返却する。"""
        with self._lock:
            return {
                (repo_root, commit)
                for (repo_root, _), loads in self._revision_loads.items()
                for commit, _ in loads
            }


def _revision_load(result: LoadResult) -> RevisionLoad:
    """読み込みの結果から文書のページの索引を作る（同じキーは先に現れた文書を残す）。"""
    pages: dict[str, Document] = {}
    files: dict[str, Document] = {}
    file_ids: dict[tuple[str, str], Document] = {}
    for document in result.documents:
        pages.setdefault(page_path(document), document)
        for path in (document.path, document.body_path):
            # 本文のファイルを持たない文書は、文書のファイルのパスだけを索引にする
            if path is None:
                continue
            files.setdefault(path, document)
            file_ids.setdefault((path, document.id), document)
    return RevisionLoad(result=result, pages=pages, files=files, file_ids=file_ids)
