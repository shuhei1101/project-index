from __future__ import annotations

from project_index.shared.lru import LruDict


def test_lru_dict_get() -> None:
    """取得したキーを最後に使用したキーにする（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    value = lru.get("a")
    dropped = lru.put("c", 3)
    # 検証
    assert value == 1
    assert dropped == [("b", 2)]


def test_lru_dict_get_when_missing() -> None:
    """無いキーは `None`（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    # 実行
    value = lru.get("a")
    # 検証
    assert value is None


def test_lru_dict_put() -> None:
    """上限を超えたら最も前に使用したキーを捨てる（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    dropped = lru.put("c", 3)
    # 検証
    assert dropped == [("a", 1)]
    assert "a" not in lru
    assert lru.get("b") == 2
    assert lru.get("c") == 3


def test_lru_dict_put_when_present() -> None:
    """既にあるキーは置き換えて最後に使用したキーにする（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    replaced = lru.put("a", 10)
    dropped = lru.put("c", 3)
    # 検証
    assert replaced == []
    assert lru.get("a") == 10
    assert dropped == [("b", 2)]


def test_lru_dict_contains() -> None:
    """有無の確認では使用した順を変えない（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    present = "a" in lru
    dropped = lru.put("c", 3)
    # 検証
    assert present is True
    assert dropped == [("a", 1)]


def test_lru_dict_iter() -> None:
    """キーを使用した順に返却し、使用した順を変えない（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    keys = list(lru)
    dropped = lru.put("c", 3)
    # 検証
    assert keys == ["a", "b"]
    assert dropped == [("a", 1)]


def test_lru_dict_values() -> None:
    """値を使用した順に返却し、使用した順を変えない（正常系）。"""
    # 準備
    lru: LruDict[str, int] = LruDict(keep=2)
    lru.put("a", 1)
    lru.put("b", 2)
    # 実行
    values = list(lru.values())
    dropped = lru.put("c", 3)
    # 検証
    assert values == [1, 2]
    assert dropped == [("a", 1)]
