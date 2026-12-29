from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from project_index.features.search.search_exclude import (
    check_exclusion,
    exclusion_of,
    is_excluded,
)
from project_index.features.search.types import Condition, Group
from project_index.features.sources.types import DocumentTable

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.features.sources.types import ServedSource, SourceConfig
    from project_index.shared.json_types import YamlObject

TODAY = date(2026, 10, 28)


EXCLUSION_FIELDS: dict[str, FieldType] = {"status": "string", "name": "string", "@chars": "number"}


def test_check_exclusion() -> None:
    """共通のキーの条件（正常系）。"""
    # 準備
    value = {"field": "status", "op": "eq", "values": ["inactive"]}
    # 実行
    violations = check_exclusion(value, "documents[0].search_exclude", fields=EXCLUSION_FIELDS)
    # 検証
    assert violations == []


def test_check_exclusion_when_unknown_op() -> None:
    """比べ方の一覧に無い op（異常系）。"""
    # 準備
    value = {"field": "status", "op": "like", "values": ["inactive"]}
    # 実行
    violations = check_exclusion(value, "documents[0].search_exclude", fields=EXCLUSION_FIELDS)
    # 検証
    assert [violation.path for violation in violations] == ["documents[0].search_exclude.op"]


def test_check_exclusion_when_body() -> None:
    """比べられない項目（異常系）。"""
    # 準備
    body = {"field": "body", "op": "contains", "values": ["x"]}
    computed = {"and": [{"field": "@chars", "op": "gt", "values": ["1"]}]}
    # 実行
    body_violations = check_exclusion(body, "documents[0].search_exclude", fields=EXCLUSION_FIELDS)
    computed_violations = check_exclusion(
        computed, "documents[1].search_exclude", fields=EXCLUSION_FIELDS
    )
    # 検証
    assert [(violation.path, violation.rule) for violation in body_violations] == [
        (
            "documents[0].search_exclude.field",
            "既定の検索から除く条件に使用できない項目です（body）",
        )
    ]
    assert [violation.path for violation in computed_violations] == [
        "documents[1].search_exclude.and[0].field"
    ]


def test_exclusion_of() -> None:
    """条件の木と無い行（正常系）。"""
    # 準備
    with_condition = DocumentTable(
        id="assets",
        paths=["assets/*.yaml"],
        schema_path="schemas/asset.schema.yaml",
        search_exclude={"or": [{"field": "status", "op": "eq", "values": ["inactive"]}]},
    )
    without_condition = DocumentTable(
        id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    # 実行
    condition = exclusion_of(with_condition)
    nothing = exclusion_of(without_condition)
    # 検証
    assert isinstance(condition, Group)
    assert condition.any_of == [Condition(field="status", op="eq", values=["inactive"])]
    assert nothing is None


def test_is_excluded(make_document: Callable[..., Document]) -> None:
    """該当する文書・しない文書・条件なし（正常系）。"""
    # 準備
    condition = Condition(field="status", op="eq", values=["inactive"])
    inactive = make_document(metadata={"id": "a2", "status": "inactive"})
    active = make_document(metadata={"id": "a1", "status": "active"})
    # 実行
    inactive_result = is_excluded(inactive, condition, fields=EXCLUSION_FIELDS, today=TODAY)
    active_result = is_excluded(active, condition, fields=EXCLUSION_FIELDS, today=TODAY)
    no_condition = is_excluded(inactive, None, fields=EXCLUSION_FIELDS, today=TODAY)
    # 検証
    assert inactive_result is True
    assert active_result is False
    assert no_condition is False


def test_exclusion_flags(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> None:
    """該当する文書だけ True（正常系）。"""
    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.search.search_exclude import exclusion_flags

    # 準備
    root = tmp_path / "sample"
    write_files(
        root,
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "assets/a1.yaml": "id: a1\nname: A1\nstatus: active\n",
            "assets/a2.yaml": "id: a2\nname: A2\nstatus: inactive\n",
            "docs/d1.yaml": "id: d1\nname: D1\nstatus: inactive\n",
        },
    )
    tables = [
        DocumentTable(
            id="assets",
            paths=["assets/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            search_exclude={"field": "status", "op": "eq", "values": ["inactive"]},
        ),
        DocumentTable(id="docs", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=tables))
    target = make_target(source)
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    documents = store.load(target).documents
    # 実行
    flags = exclusion_flags(target, documents, store=store, today=TODAY)
    # 検証
    assert [document.id for document in documents] == ["a1", "a2", "d1"]
    assert flags == [False, True, False]


def test_exclusion_flags_when_no_exclusion(
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """除く条件を持たない配信元（正常系）。"""
    from project_index.features.search.search_exclude import exclusion_flags

    class _FailingStore:
        """呼ばれたら失敗する文書のストアの偽物。"""

        def row_schema(self, target: object, kind: str) -> dict[str, object]:
            msg = f"row_schema を呼んだ: {kind}"
            raise AssertionError(msg)

    # 準備
    target = make_target(make_served_source())
    documents = [make_document(id="doc-1"), make_document(id="doc-2")]
    # 実行
    flags = exclusion_flags(target, documents, store=_FailingStore(), today=TODAY)  # pyright: ignore[reportArgumentType]
    # 検証
    assert flags == [False, False]


def test_exclusion_flags_when_schema_target(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """スキーマを参照する場所を指定する（正常系）。"""
    import dataclasses

    from project_index.features.documents.store import DocumentStore
    from project_index.features.history.snapshot import SnapshotStore
    from project_index.features.search.search_exclude import exclusion_flags

    # 準備
    root = tmp_path / "sample"
    write_files(
        root,
        {
            "schemas/rule.schema.yaml": "type: object\n",
            "assets/a1.yaml": "id: a1\nname: A1\nstatus: active\n",
            "assets/a2.yaml": "id: a2\nname: A2\nstatus: inactive\n",
            "docs/d1.yaml": "id: d1\nname: D1\nstatus: inactive\n",
        },
    )
    tables = [
        DocumentTable(
            id="assets",
            paths=["assets/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            search_exclude={"field": "status", "op": "eq", "values": ["inactive"]},
        ),
        DocumentTable(id="docs", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml"),
    ]
    source = make_served_source(root=root, config=make_source_config(documents=tables))
    startup = make_target(source)
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    documents = store.load(startup).documents
    received: list[str | None] = []
    row_schema = store.row_schema

    def _recording(target: Target, kind: str) -> YamlObject:
        received.append(target.ref)
        return row_schema(target, kind)

    monkeypatch.setattr(store, "row_schema", _recording)
    # 実行
    flags = exclusion_flags(
        dataclasses.replace(startup, ref="main"),
        documents,
        store=store,
        today=TODAY,
        schema_target=startup,
    )
    # 検証
    assert flags == [False, True, False]
    assert received == [None, None]
