from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from project_index.features.sources.path_matcher import compile_path_matcher, normalize_match_path

ALL_PATTERNS = (
    "**/*.md",
    "docs/**",
    "docs/*.md",
    "docs/[ab].md",
    "docs/?.md",
    "./docs/*.md",
    "docs//*.md",
    "docs/a.md",
    "**",
    "*",
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("docs/pr/1/a.md", True, id="path-pattern"),
        pytest.param("x/docs/pr/a.md", False, id="path-pattern-in-deeper-folder"),
        pytest.param("docs/README.md", True, id="name-pattern"),
        pytest.param("docs/README.md/a.md", False, id="name-pattern-on-folder"),
    ],
)
def test_path_matcher_excludes(path: str, *, expected: bool) -> None:
    """`/` を含む値はパス全体、含まない値はファイル名と照合する（正常系）。"""
    # 準備
    matcher = compile_path_matcher((), ("docs/pr/**", "README.md"))
    # 実行
    result = matcher.excludes(path)
    # 検証
    assert result is expected


def test_path_matcher_excludes_when_empty() -> None:
    """`exclude` の無い行（正常系）。"""
    # 準備
    matcher = compile_path_matcher(("docs/*.md",), ())
    # 実行
    result = matcher.excludes("docs/a.md")
    # 検証
    assert result is False


@pytest.mark.parametrize(
    "path",
    [
        "docs/a.md",
        "docs/x/b.md",
        "docs/.hidden/c.md",
        ".x",
        "docs/A.md",
        "docs/a\nb.md",
        "docs/a.mdx",
        "src/a.py",
    ],
)
@pytest.mark.parametrize(
    "patterns",
    [
        *(pytest.param((pattern,), id=pattern) for pattern in ALL_PATTERNS),
        pytest.param(ALL_PATTERNS, id="all"),
    ],
)
def test_path_matcher_matches_when_compared_with_full_match(
    patterns: tuple[str, ...], path: str
) -> None:
    """`PurePosixPath.full_match` と同じ結果になる（正常系）。"""
    # 準備
    matcher = compile_path_matcher(patterns, ())
    # 標準ライブラリの照合を正解にする
    expected = any(PurePosixPath(path).full_match(pattern) for pattern in patterns)
    # 実行
    result = matcher.matches(path)
    # 検証
    assert result is expected


def test_path_matcher_matches_when_no_paths() -> None:
    """`paths` の無い行（SQLite の表の行）（正常系）。"""
    # 準備
    matcher = compile_path_matcher((), ())
    # 実行
    result = matcher.matches("docs/a.md")
    # 検証
    assert result is False


def test_compile_path_matcher_when_same_definition() -> None:
    """同じ組は使い回し、違う組は新しく作る（正常系）。"""
    # 実行
    first = compile_path_matcher(("docs/*.md",), ("README.md",))
    second = compile_path_matcher(("docs/*.md",), ("README.md",))
    other = compile_path_matcher(("src/*.py",), ("README.md",))
    # 検証
    assert second is first
    assert other is not first


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("docs//a.md", "docs/a.md", id="double-slash"),
        pytest.param("./docs/a.md", "docs/a.md", id="leading-dot"),
        pytest.param("docs/a.md/", "docs/a.md", id="trailing-slash"),
        pytest.param("docs/a.md", "docs/a.md", id="normalized"),
        pytest.param("docs/../a.md", "docs/../a.md", id="parent"),
        pytest.param(".", "", id="dot"),
        pytest.param("", "", id="empty"),
    ],
)
def test_normalize_match_path(path: str, expected: str) -> None:
    """正規化が要るパスと要らないパス（正常系）。"""
    # 実行
    result = normalize_match_path(path)
    # 検証
    assert result == expected
