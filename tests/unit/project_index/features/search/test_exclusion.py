from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.search.exclusion import search_exclude_violations

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject


def test_search_exclude_violations() -> None:
    """スキーマの項目で検査する（正常系）。"""
    # 準備
    schema: YamlObject = {"properties": {"priority": {"type": "string"}}}
    known = {"field": "priority", "op": "eq", "values": ["inactive"]}
    missing = {"field": "missing", "op": "eq", "values": ["x"]}
    # 実行
    known_violations = search_exclude_violations(known, "documents[0].search_exclude", schema)
    missing_violations = search_exclude_violations(missing, "documents[1].search_exclude", schema)
    # 検証
    assert known_violations == []
    assert [violation.path for violation in missing_violations] == [
        "documents[1].search_exclude.field"
    ]
