import os
from typing import TYPE_CHECKING

from project_index.shared.use_order import UseOrder

if TYPE_CHECKING:
    from pathlib import Path


def _file(folder: Path, name: str, mtime_sec: int) -> Path:
    """更新日時を秒で決めたファイルを作る。"""
    path = folder / name
    path.write_text(name, encoding="utf-8")
    os.utime(path, ns=(mtime_sec * 1_000_000_000, mtime_sec * 1_000_000_000))
    return path


def test_use_order_touch(tmp_path: Path) -> None:
    """使用した順に並べる（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 1)
    b = _file(tmp_path, "b", 1)
    c = _file(tmp_path, "c", 1)
    order = UseOrder()
    # 実行
    order.touch(c)
    order.touch(a)
    order.touch(b)
    # 検証
    assert order.oldest_first([a, b, c]) == [c, a, b]


def test_use_order_touch_when_touched_again(tmp_path: Path) -> None:
    """使用し直したパスを最後にする（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 1)
    b = _file(tmp_path, "b", 1)
    order = UseOrder()
    order.touch(a)
    order.touch(b)
    # 実行
    order.touch(a)
    # 検証
    assert order.oldest_first([a, b]) == [b, a]


def test_use_order_forget(tmp_path: Path) -> None:
    """除いたパスは記録の無いパスとして並べる（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 1)
    b = _file(tmp_path, "b", 1)
    order = UseOrder()
    order.touch(a)
    order.touch(b)
    # 実行
    order.forget(b)
    os.utime(b, ns=(2_000_000_000, 2_000_000_000))
    # 検証
    assert order.oldest_first([a, b]) == [b, a]


def test_use_order_clear(tmp_path: Path) -> None:
    """記録を全て除いたパスは記録の無いパスとして並べる（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 2)
    b = _file(tmp_path, "b", 2)
    order = UseOrder()
    order.touch(a)
    order.touch(b)
    # 実行
    order.clear()
    os.utime(b, ns=(1_000_000_000, 1_000_000_000))
    # 検証
    assert order.oldest_first([a, b]) == [b, a]


def test_use_order_oldest_first_when_not_touched(tmp_path: Path) -> None:
    """記録の無いパスは更新日時の古い順、同じ更新日時は名前の順（正常系）。"""
    # 準備
    b = _file(tmp_path, "b", 1)
    a = _file(tmp_path, "a", 2)
    c = _file(tmp_path, "c", 2)
    order = UseOrder()
    # 実行
    result = order.oldest_first([c, a, b])
    # 検証
    assert result == [b, a, c]


def test_use_order_oldest_first_when_mixed(tmp_path: Path) -> None:
    """記録の無いパスは記録のあるパスより古い（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 1)
    b = _file(tmp_path, "b", 2)
    order = UseOrder()
    order.touch(a)
    # 実行
    result = order.oldest_first([a, b])
    # 検証
    assert result == [b, a]


def test_use_order_oldest_first_when_missing(tmp_path: Path) -> None:
    """無いパスは更新日時 0 として並べる（正常系）。"""
    # 準備
    a = _file(tmp_path, "a", 1)
    z = tmp_path / "z"
    order = UseOrder()
    # 実行
    result = order.oldest_first([a, z])
    # 検証
    assert result == [z, a]


def test_use_order_number_of_when_touched_again(tmp_path: Path) -> None:
    """使用し直すたびに番号が増える（正常系）。"""
    # 準備
    a = tmp_path / "a"
    b = tmp_path / "b"
    order = UseOrder()
    # 実行
    order.touch(a)
    first = order.number_of(a)
    order.touch(b)
    order.touch(a)
    second = order.number_of(a)
    # 検証
    assert first == 1
    assert second == 3


def test_use_order_number_of_when_not_recorded(tmp_path: Path) -> None:
    """使用していないパスの番号は無い（正常系）。"""
    # 準備
    order = UseOrder()
    # 実行
    result = order.number_of(tmp_path / "a")
    # 検証
    assert result is None


def test_use_order_number_of_when_forgotten(tmp_path: Path) -> None:
    """記録から除いたパスの番号は無い（正常系）。"""
    # 準備
    a = tmp_path / "a"
    order = UseOrder()
    order.touch(a)
    order.forget(a)
    # 実行
    result = order.number_of(a)
    # 検証
    assert result is None
