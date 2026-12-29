from __future__ import annotations

import os
from typing import TYPE_CHECKING

from project_index.shared.child_env import child_process_env

if TYPE_CHECKING:
    import pytest


def test_child_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """環境変数全体に重ねる（正常系）。"""
    # 準備
    monkeypatch.setenv("PATH", "/usr/bin")
    # 実行
    result = child_process_env({"LC_ALL": "C"})
    result["PATH"] = "/changed"
    # 検証
    assert result["LC_ALL"] == "C"
    assert os.environ["PATH"] == "/usr/bin"


def test_child_process_env_keeps_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """重ねない環境変数は元の値（正常系）。"""
    # 準備
    monkeypatch.setenv("PATH", "/usr/bin")
    # 実行
    result = child_process_env({"LC_ALL": "C"})
    # 検証
    assert result["PATH"] == "/usr/bin"


def test_child_process_env_when_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """値が None のキーを除く（正常系）。"""
    # 準備
    monkeypatch.setenv("B", "outer")
    # 実行
    result = child_process_env({"B": None})
    # 検証
    assert "B" not in result
