"""リビジョンを丸ごと読み込んだ結果と、文書のページの索引のキャッシュ。"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.documents.budget import documents_weight
from project_index.features.documents.pages import page_path
from project_index.features.documents.types import Document, LoadResult
from project_index.shared.lru import LruDict

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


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

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.versions: dict[tuple[Path, str], int] = {}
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
        loaded = _revision_load(load())
        with self._lock:
            loads = self._revision_loads.setdefault(group, LruDict(keep=REVISION_LOAD_KEEP))
            # PoC: 保持する結果が変わった回数
            self.versions[group] = self.versions.get(group, 0) + 1
            # 上限を超えたら、最も前に使用した commit の結果から捨てる
            loads.put(key, loaded)
        return loaded

    def drop_group(self, group: tuple[Path, str]) -> None:
        """PoC: 配信元の読み込みの結果を全て破棄する。"""
        with self._lock:
            self._revision_loads.pop(group, None)

    def orphan_bytes(self, group: tuple[Path, str], held: set[int]) -> int:
        """PoC: ファイルごとの結果に無い（`held` に無い）文書だけの大きさの見積もり。"""
        with self._lock:
            loads = self._revision_loads.get(group)
            results = [] if loads is None else [load.result for load in loads._items.values()]
        orphans = {id(d): d for r in results for d in r.documents if id(d) not in held}
        return documents_weight(list(orphans.values()))

    def peek(
        self, group: tuple[Path, str], key: tuple[str, tuple[str, ...]]
    ) -> RevisionLoad | None:
        """保持したリビジョンの読み込みの結果を、読み込まずに返却する（無ければ `None`）。"""
        with self._lock:
            loads = self._revision_loads.get(group)
            return None if loads is None else loads.get(key)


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
