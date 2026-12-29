"""配信元が起動時に読んだ行のスキーマと、`records` の行のスキーマ。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from project_index.shared.narrowing import is_dict
from project_index.shared.schema_merge import find_keyword_schema, find_property_schema
from project_index.shared.schema_refs import resolve_schema_refs

if TYPE_CHECKING:
    from collections.abc import Mapping

    from project_index.features.sources.types import DocumentTable, ServedSource
    from project_index.shared.json_types import YamlMapping, YamlObject


def startup_schema(source: ServedSource, table: DocumentTable) -> YamlObject:
    """配信元が起動時に読んだ行のスキーマを、`$ref` を解いて返す。"""
    startup = source.schemas.get(table.id, {})
    # ほかの配信元の参照は、起動時に参照先のリビジョンで `$ref` まで解いてある
    if not isinstance(table.schema_path, str):
        return dict(startup)
    return resolve_schema_refs(startup, source.config_root / table.schema_path)


def records_item_schema(schema: YamlMapping, records: str) -> YamlObject | None:
    """ファイル全体のスキーマから `records` の要素 1 つのスキーマ（`properties.{records}.items`）を取り出す。"""
    # `$ref` と同じ階層のキーを合わせたスキーマは、`allOf` の要素に項目を持つことがある
    array = find_property_schema(cast("Mapping[object, object]", schema), records)
    items = find_keyword_schema(array, "items") if is_dict(array) else None
    if not is_dict(items):
        return None
    return cast("YamlObject", items)
