"""文書の行の `paths`・`exclude` と、ファイルのパスの照合。"""

import functools
import glob
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# 保持する `paths`・`exclude` の組の数（超えたら、最も前に使用した組から捨てる）
PATH_MATCHER_KEEP = 512


@dataclass(frozen=True, slots=True, kw_only=True)
class PathMatcher:
    """1 つの文書の行の `paths`・`exclude` を、照合の対象ごとにまとめたコンパイル済みの正規表現。"""

    # 値の無い項目は `None`（どのパスにも該当しない）
    paths: re.Pattern[str] | None
    # `/` を含む `exclude`。パス全体と照合する
    excluded_paths: re.Pattern[str] | None
    # `/` を含まない `exclude`。ファイル名と照合する
    excluded_names: re.Pattern[str] | None

    def excludes(self, path: str) -> bool:
        """正規化済みのパスが `exclude` のどれかに該当するかを返却する。"""
        if self.excluded_paths is not None and self.excluded_paths.match(path):
            return True
        # ファイル名は、最後の `/` より後ろ
        name = path.rpartition("/")[2]
        return self.excluded_names is not None and self.excluded_names.match(name) is not None

    def matches(self, path: str) -> bool:
        """正規化済みのパスが `paths` に該当し、`exclude` に該当しないかを返却する。"""
        if self.paths is None or not self.paths.match(path):
            return False
        return not self.excludes(path)


# 保持するのはコンパイルの結果のみ。18,171 ファイル × 48 行の照合は 0.1 秒未満のため、パスごとの結果は保持しない
@functools.lru_cache(maxsize=PATH_MATCHER_KEEP)
def compile_path_matcher(paths: tuple[str, ...], exclude: tuple[str, ...]) -> PathMatcher:
    """`paths`・`exclude` の組からパスの照合を作り、同じ組では作った結果を使い回す。"""
    return PathMatcher(
        paths=_compile_globs(paths),
        # パス全体とファイル名のどちらと照合するかは、正規化する前の値の `/` の有無で決める
        excluded_paths=_compile_globs([item for item in exclude if "/" in item]),
        excluded_names=_compile_globs([item for item in exclude if "/" not in item]),
    )


def normalize_match_path(path: str) -> str:
    """パスか glob を、`PurePosixPath.full_match` が照合に使用する文字列にする。"""
    target = PurePosixPath(path)
    # 要素の無いパスの文字列は `.` になるため、空の文字列にする
    return str(target) if target.parts else ""


def _compile_globs(patterns: Sequence[str]) -> re.Pattern[str] | None:
    """glob の並びを、どれかに一致すれば一致する 1 つの正規表現にする（空なら `None`）。"""
    if not patterns:
        return None
    # `PurePosixPath.full_match` と同じ変換（`**` は 0 個以上のフォルダ、隠しファイルにも該当する）
    sources = [
        glob.translate(normalize_match_path(item), recursive=True, include_hidden=True, seps="/")
        for item in patterns
    ]
    return re.compile("|".join(f"(?:{source})" for source in sources))
