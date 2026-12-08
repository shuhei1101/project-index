from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).parents[3]
PACKAGE_DIR = REPO_ROOT / "src" / "project_index"
BASELINE = Path(__file__).with_name("module_lines_baseline.json")
# これ以上の行数のモジュールを、基準に記録して増やさない
MAX_LINES = 400


def _line_counts() -> dict[str, int]:
    """`src/project_index` の `.py` ごとの行数（パスは `src/` からの相対）。"""
    return {
        path.relative_to(PACKAGE_DIR.parent).as_posix(): len(
            path.read_text(encoding="utf-8").splitlines()
        )
        for path in sorted(PACKAGE_DIR.rglob("*.py"))
    }


def _baseline() -> dict[str, int]:
    """基準のファイルのパス → 行数。"""
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _new_large_modules() -> list[str]:
    """基準に無いのに上限以上になったモジュール。"""
    baseline = _baseline()
    return [
        f"{path}: {lines} 行"
        for path, lines in _line_counts().items()
        if lines >= MAX_LINES and path not in baseline
    ]


def _grown_modules() -> list[str]:
    """基準のモジュールのうち、基準より行数が増えたもの。"""
    counts = _line_counts()
    return [
        f"{path}: 基準 {lines} 行・今 {counts[path]} 行"
        for path, lines in _baseline().items()
        if path in counts and counts[path] > lines
    ]


def _stale_rows() -> list[str]:
    """基準のモジュールのうち、無いか基準より減ったもの（基準は全て上限以上）。"""
    counts = _line_counts()
    return [
        f"{path}: 基準 {lines} 行・今 {counts.get(path)} 行"
        for path, lines in _baseline().items()
        if counts.get(path, 0) < lines
    ]


def test_module_lines_when_new_module() -> None:
    """基準に無いモジュールが上限以上にならない（正常系）。"""
    # 実行
    result = _new_large_modules()
    # 検証
    assert result == []


def test_module_lines_when_baseline_module() -> None:
    """基準のモジュールが基準より増えない（正常系）。"""
    # 実行
    result = _grown_modules()
    # 検証
    assert result == []


def test_module_lines_when_stale_baseline() -> None:
    """基準の行が今の行数と合う（正常系）。"""
    # 実行
    result = _stale_rows()
    # 検証
    assert result == []
