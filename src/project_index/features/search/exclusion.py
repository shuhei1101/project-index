"""文書の行の `search_exclude` を、行のスキーマから作った項目で検査する。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.search.fields import known_fields
from project_index.features.search.search_exclude import check_exclusion

if TYPE_CHECKING:
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlObject

__all__ = ["search_exclude_violations"]


def search_exclude_violations(value: object, path: str, schema: YamlObject) -> list[Violation]:
    """行のスキーマから使用できる項目を作り、`search_exclude` の違反を返す。"""
    return check_exclusion(value, path, fields=known_fields([schema]))
