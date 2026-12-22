"""上限つきで、最も前に使用したキーから捨てる辞書。"""

from __future__ import annotations

from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, ValuesView


class LruDict[K, V]:
    """上限を超えたら最も前に使用したキーから捨てる辞書（排他は呼び出し元が持つ）。"""

    def __init__(self, *, keep: int) -> None:
        # 持つキーの数の上限
        self.keep = keep
        # 使用した順（先頭が最も前に使用したキー）
        self._items: OrderedDict[K, V] = OrderedDict()

    def get(self, key: K) -> V | None:
        """キーの値を返却し、最後に使用したキーにする（無ければ `None`）。"""
        if key not in self._items:
            return None
        self._items.move_to_end(key)
        return self._items[key]

    def put(self, key: K, value: V) -> list[tuple[K, V]]:
        """値を入れて最後に使用したキーにし、上限を超えた分を先頭から捨てて、捨てたキーと値を返却する。"""
        self._items[key] = value
        self._items.move_to_end(key)
        dropped: list[tuple[K, V]] = []
        while len(self._items) > self.keep:
            dropped.append(self._items.popitem(last=False))
        return dropped

    def pop(self, key: K) -> V | None:
        """キーを除いて値を返却する（無ければ `None`）。"""
        return self._items.pop(key, None)

    def __contains__(self, key: object) -> bool:
        """キーがあるか（使用した順を変えない）。"""
        return key in self._items

    def __iter__(self) -> Iterator[K]:
        """キーを使用した順に返却する（使用した順を変えない）。"""
        return iter(self._items)

    def values(self) -> ValuesView[V]:
        """値を使用した順に返却する（使用した順を変えない）。"""
        return self._items.values()

    def __len__(self) -> int:
        """持っているキーの数。"""
        return len(self._items)

    def clear(self) -> None:
        """全てのキーを捨てる。"""
        self._items.clear()
