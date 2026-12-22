"""PoC: 内容が同じ文書を 1 つのオブジェクトで共有し、生きている文書の大きさの合計を持つ。"""

from __future__ import annotations

import os
import threading
import weakref
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from project_index.features.documents.types import Document

ENABLED = os.environ.get("PI_POC_SHARE", "0") == "1"


class _Ref(weakref.ref["Document"]):
    """破棄されたときに大きさを差し引けるよう、キーと大きさを持つ弱参照。"""

    __slots__ = ("key", "size")
    key: tuple[object, ...]
    size: int


class DocumentPool:
    """(配信元, パス, 行, 要素の番号, バージョン, 日時) ごとに、生きている文書を弱参照で持つ。"""

    def __init__(self) -> None:
        # 弱参照の破棄の通知は、ロックを持つスレッドの中でも呼ばれる
        self._lock = threading.RLock()
        self._refs: dict[tuple[object, ...], _Ref] = {}
        self.total = 0
        self.shared = 0

    def share(self, document: Document) -> Document:
        """同じ内容の文書があればそれを返却し、無ければ渡された文書を記録して返却する。"""
        key = (
            document.source_id,
            document.path,
            document.kind,
            document.record_index,
            document.version,
            document.created,
            document.updated,
        )
        with self._lock:
            ref = self._refs.get(key)
            found = None if ref is None else ref()
            if found is not None:
                if (
                    found.body == document.body
                    # 本文のファイルを持たない文書は、本文が同じなら値も同じ。メタデータは値から決まる
                    and (document.body_path is None or found.data == document.data)
                ):
                    self.shared += 1
                    return found
                return document
            from project_index.features.documents.budget import document_weight

            new = _Ref(document, self._gone)
            new.key = key
            new.size = document_weight(document)
            self._refs[key] = new
            self.total += new.size
        return document

    def _gone(self, ref: _Ref) -> None:
        with self._lock:
            self.total -= ref.size
            if self._refs.get(ref.key) is ref:
                del self._refs[ref.key]

    def __len__(self) -> int:
        return len(self._refs)


POOL = DocumentPool()
