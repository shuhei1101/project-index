"""共通のキーの値の型の判定と、型に合わない共通のキーの同期のずれの行。"""

from __future__ import annotations

from operator import itemgetter
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from pydantic import JsonValue, TypeAdapter, ValidationError

from project_index.features.documents.fields import METADATA_FIELD_TYPES, MetadataFieldType

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from project_index.features.documents.types import Document

__all__ = ["COMMON_KEY_ADAPTERS", "mismatched_common_key_lines", "mismatched_common_keys"]

# 共通のキーの型ごとの値の型の注釈（記載しないことを表す None を許可する）
_FIELD_TYPE_ANNOTATIONS: Mapping[MetadataFieldType, object] = MappingProxyType(
    {"string": str | None, "array": list[JsonValue] | None, "number": int | None}
)
# 共通のキーごとの値の検証。モジュールの読み込みで 1 回だけ作る
COMMON_KEY_ADAPTERS: Mapping[str, TypeAdapter[object]] = MappingProxyType(
    {
        key: TypeAdapter[object](cast("type[object]", _FIELD_TYPE_ANNOTATIONS[field_type]))
        for key, field_type in METADATA_FIELD_TYPES.items()
    }
)


def mismatched_common_keys(metadata: Mapping[str, object]) -> list[tuple[str, str]]:
    """文書の `metadata` のうち、値が宣言した型に合わない共通のキーと値の型の名前を返却する。"""
    mismatched: list[tuple[str, str]] = []
    # 宣言の順にたどり、共通のキーでないキーは検証しない
    for key, adapter in COMMON_KEY_ADAPTERS.items():
        if key not in metadata:
            continue
        value = metadata[key]
        try:
            # strict にして "8080" を 8080 に変えない
            adapter.validate_python(value, strict=True)
        except ValidationError:
            mismatched.append((key, type(value).__name__))
    return mismatched


def mismatched_common_key_lines(documents: Iterable[Document]) -> list[str]:
    """文書ごとの型に合わない共通のキーを、同期のずれの行にして文書のパスの順に並べる。"""
    pairs = [
        (document.path, f"{document.kind}: {document.id}: {key}（{value_type}）")
        for document in documents
        for key, value_type in mismatched_common_keys(document.metadata)
    ]
    # 安定な並べ替えで、同じパスの中は文書の順と宣言の順を保つ
    return [line for _, line in sorted(pairs, key=itemgetter(0))]
