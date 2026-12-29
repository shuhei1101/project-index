import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[3]
# Python のファイルを配置するフォルダ
SOURCE_DIRS = ("src", "tests", "scripts", "plugins")


def _has_future_annotations(source: str) -> bool:
    """ソースが `__future__` から `annotations` を import しているか（文字列の中の記載は対象にしない）。"""
    return any(
        alias.name == "annotations"
        for node in ast.parse(source).body
        if isinstance(node, ast.ImportFrom) and node.module == "__future__"
        for alias in node.names
    )


def _files_with_future_annotations() -> list[str]:
    """`SOURCE_DIRS` の `.py` のうち、import を持つファイルのリポジトリの直下からのパス。"""
    return [
        path.relative_to(REPO_ROOT).as_posix()
        for folder in SOURCE_DIRS
        for path in sorted((REPO_ROOT / folder).rglob("*.py"))
        if _has_future_annotations(path.read_text(encoding="utf-8"))
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("from __future__ import annotations\n", True, id="annotations"),
        pytest.param(
            '"""説明。"""\n\nfrom __future__ import division, annotations\n',
            True,
            id="multiple_names",
        ),
        pytest.param('TEXT = "from __future__ import annotations"\n', False, id="string"),
        pytest.param("import annotations\n", False, id="other_module"),
    ],
)
def test_has_future_annotations(source: str, *, expected: bool) -> None:
    """import の有無を構文で判定する（正常系）。"""
    # 実行
    result = _has_future_annotations(source)
    # 検証
    assert result is expected


def test_files_with_future_annotations() -> None:
    """どの `.py` も import を持たない（正常系）。"""
    # 実行
    result = _files_with_future_annotations()
    # 検証
    assert result == []
