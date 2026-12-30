"""JSON Schema を検査の合否を変えずに 1 つに合わせる処理と、合わせたスキーマから項目のスキーマを取得する処理。"""

from functools import reduce
from typing import TYPE_CHECKING, Literal

from jsonschema import Draft202012Validator

from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# 検査の合否に影響するキー（含まれないキーは説明のキーとして扱う）
CHECK_KEYWORDS = frozenset(
    {*Draft202012Validator.VALIDATORS, "then", "else", "minContains", "maxContains"}
)

# 同じ階層と `allOf` の要素が評価した項目によって合否が変わるキー
UNEVALUATED_KEYWORDS = ("unevaluatedProperties", "unevaluatedItems")

# 互いに影響するため、専用の合わせ方をするキー
_OBJECT_KEYWORDS = ("properties", "patternProperties", "additionalProperties")
_ARRAY_KEYWORDS = ("prefixItems", "items")
_SEPARATE_KEYWORDS = frozenset({*_OBJECT_KEYWORDS, *_ARRAY_KEYWORDS, "required", "allOf"})

# 互いに影響するため、組のまま追加するか残すキー
_KEYWORD_GROUPS = (("contains", "minContains", "maxContains"), ("if", "then", "else"))


def merge_ref_siblings(target: object, siblings: Mapping[object, object]) -> object:
    """`$ref` の参照先の中身と、`$ref` と同じ階層のキーを、両方を満たすスキーマに合わせる。"""
    if is_dict(target):
        annotations = {**_annotations(target), **_annotations(siblings)}
        target_checks = _checks(target)
        sibling_checks = _checks(siblings)
        # 両方が検査のキーを持つ: 同じ階層の `unevaluated*` は参照先が評価した項目を参照できる
        if target_checks and sibling_checks:
            # 参照先が `unevaluated*` を持つ: 同じ階層のキーを参照させないため、参照先を `allOf` の要素にする
            # 必要な場合に限る: 最上位の `allOf` は、`create` で作る文書の ID の扱いを変える
            if _has_unevaluated(target_checks):
                element = _element(annotations, target_checks)
                return {
                    **annotations,
                    **sibling_checks,
                    "allOf": [*_as_list(sibling_checks.get("allOf")), element],
                }
            return _merge_checks(annotations, target_checks, sibling_checks)
    return merge_schemas(target, dict(siblings))


def merge_schemas(target: object, other: object) -> object:
    """同じ値を別々に検査する 2 つのスキーマを、両方を満たす 1 つのスキーマに合わせる。"""
    # どちらかが `false`: どの値も合格しない
    if target is False or other is False:
        return False
    # 片方が `true`: もう片方のみで合否を決定する
    if not is_dict(other):
        return target
    if not is_dict(target):
        return other if target is True else target
    annotations = {**_annotations(target), **_annotations(other)}
    target_checks = _checks(target)
    other_checks = _checks(other)
    # 検査のキーを片方のみが持つ
    if not target_checks or not other_checks:
        return {**annotations, **target_checks, **other_checks}
    # `unevaluated*` を持つ: 互いの評価した項目を参照させないため、別々の要素にする
    if _has_unevaluated(target_checks) or _has_unevaluated(other_checks):
        elements = [_element(annotations, target_checks), _element(annotations, other_checks)]
        return {**annotations, "allOf": elements}
    return _merge_checks(annotations, target_checks, other_checks)


def find_property_schema(schema: Mapping[object, object], key: str) -> object:
    """辞書のスキーマの `properties` と `allOf` の要素から、キーの項目のスキーマを取得する。"""
    own = _as_dict(schema.get("properties")).get(key)
    elements = [find_property_schema(element, key) for element in _all_of(schema)]
    return _merge_found([*elements, own])


def find_keyword_schema(
    schema: Mapping[object, object], keyword: Literal["items", "additionalProperties"]
) -> object:
    """スキーマの最上位と `allOf` の要素から、`items`・`additionalProperties` のスキーマを取得する。"""
    elements = [find_keyword_schema(element, keyword) for element in _all_of(schema)]
    return _merge_found([*elements, schema.get(keyword)])


def _merge_found(schemas: Iterable[object]) -> object:
    """見つかったスキーマを順に合わせる（説明のキーは後のスキーマを優先し、1 つも無ければ `None`）。"""
    found = [schema for schema in schemas if schema is not None]
    return reduce(merge_schemas, found) if found else None


def _all_of(schema: Mapping[object, object]) -> list[dict[object, object]]:
    """`allOf` の要素のうち、辞書のスキーマを返却する。"""
    return [element for element in _as_list(schema.get("allOf")) if is_dict(element)]


def _as_dict(value: object) -> dict[object, object]:
    """値を辞書として返却する（辞書でなければ空の辞書）。"""
    return value if is_dict(value) else {}


def _as_list(value: object) -> list[object]:
    """値を配列として返却する（配列でなければ空の配列）。"""
    return value if is_list(value) else []


def _annotations(schema: Mapping[object, object]) -> dict[object, object]:
    """検査の合否に影響しない説明のキーのみを取り出す。"""
    return {key: value for key, value in schema.items() if key not in CHECK_KEYWORDS}


def _checks(schema: Mapping[object, object]) -> dict[object, object]:
    """検査のキーのみを取り出す。"""
    return {key: value for key, value in schema.items() if key in CHECK_KEYWORDS}


def _pick(schema: Mapping[object, object], keys: Iterable[str]) -> dict[object, object]:
    """スキーマが持つキーのみを取り出す。"""
    return {key: schema[key] for key in keys if key in schema}


def _has_unevaluated(schema: Mapping[object, object]) -> bool:
    """最上位に `unevaluated*` を持つか。"""
    return any(key in schema for key in UNEVALUATED_KEYWORDS)


def _element(
    annotations: Mapping[object, object], checks: Mapping[object, object]
) -> dict[object, object]:
    """`allOf` の要素を作る（違反に添える説明を参照できるよう、`$` で始まるキー以外の説明のキーも入れる）。"""
    kept = {key: value for key, value in annotations.items() if not str(key).startswith("$")}
    return {**kept, **checks}


def _is_same(left: object, right: object) -> bool:
    """値が型を含めて等しいか（`1` と `true` を区別する）。"""
    if is_dict(left) and is_dict(right):
        return left.keys() == right.keys() and all(_is_same(left[key], right[key]) for key in left)
    if is_list(left) and is_list(right):
        return len(left) == len(right) and all(map(_is_same, left, right, strict=True))
    return type(left) is type(right) and left == right


def _merge_checks(
    annotations: Mapping[object, object],
    target: dict[object, object],
    other: dict[object, object],
) -> dict[object, object]:
    """検査のキーを互いに影響する組ごとに合わせ、合わせられないキーを `allOf` の最後の要素にする。"""
    merged = dict(target)
    rest: dict[object, object] = {}
    # 辞書の項目 → 必須のキー → 配列の要素 → そのほかのキーの順に合わせる
    for group_merged, group_rest in (
        _merge_properties(_pick(target, _OBJECT_KEYWORDS), _pick(other, _OBJECT_KEYWORDS)),
        _merge_required(target, other),
        _merge_items(_pick(target, _ARRAY_KEYWORDS), _pick(other, _ARRAY_KEYWORDS)),
        _merge_groups(target, other),
    ):
        merged.update(group_merged)
        rest.update(group_rest)
    elements = [*_as_list(target.get("allOf")), *_as_list(other.get("allOf"))]
    if rest:
        elements.append(_element(annotations, rest))
    if elements:
        merged["allOf"] = elements
    return {**annotations, **merged}


def _covers(owner: Mapping[object, object], other: Mapping[object, object]) -> bool:
    """`other` の項目を合わせても、`owner` の `additionalProperties` の対象が変わらないか。"""
    if "additionalProperties" not in owner:
        return True
    names = _as_dict(owner.get("properties")).keys()
    return _as_dict(other.get("properties")).keys() <= names and "patternProperties" not in other


def _is_mergeable(target: Mapping[object, object], other: Mapping[object, object]) -> bool:
    """両方の `properties`・`patternProperties`・`additionalProperties` を 1 つに合わせられるか。"""
    return _covers(target, other) and _covers(other, target)


def _merge_named(
    target: Mapping[object, object], other: Mapping[object, object]
) -> dict[object, object]:
    """名前ごとのスキーマを、同じ名前は合わせ、片方のみの名前は追加する。"""
    return {
        **target,
        **{
            name: merge_schemas(target[name], schema) if name in target else schema
            for name, schema in other.items()
        },
    }


def _merge_properties(
    target: dict[object, object], other: dict[object, object]
) -> tuple[dict[object, object], dict[object, object]]:
    """`properties`・`patternProperties`・`additionalProperties` を合わせ、合わせたキーと残りを返却する。"""
    # 1 つに合わせられる: キーごとに合わせ、残りは無い
    if _is_mergeable(target, other):
        named = {
            key: _merge_named(_as_dict(target.get(key)), _as_dict(other.get(key)))
            for key in ("properties", "patternProperties")
            if key in target or key in other
        }
        additional = _merge_named(
            _pick(target, ("additionalProperties",)), _pick(other, ("additionalProperties",))
        )
        return {**named, **additional}, {}
    return _split_properties(target, other)


def _split_properties(
    target: dict[object, object], other: dict[object, object]
) -> tuple[dict[object, object], dict[object, object]]:
    """両方にある名前の項目のみを合わせ、`other` の 3 つのキーを残りにして返却する。"""
    target_names = _as_dict(target.get("properties"))
    other_names = _as_dict(other.get("properties"))
    merged = dict(target)
    rest = dict(other)
    if target_names:
        shared = {name: schema for name, schema in other_names.items() if name in target_names}
        merged["properties"] = _merge_named(target_names, shared)
    # 合わせ終えた名前は `true` にし、`additionalProperties` の対象にならないよう名前を残す
    if other_names:
        rest["properties"] = {
            name: True if name in target_names else schema for name, schema in other_names.items()
        }
    return merged, rest


def _merge_required(
    target: Mapping[object, object], other: Mapping[object, object]
) -> tuple[dict[object, object], dict[object, object]]:
    """`required` を和集合にし、残す項目のみにある名前は残りの `required` に分ける。"""
    names = _as_list(target.get("required"))
    added = [name for name in _as_list(other.get("required")) if name not in names]
    # 項目を 1 つに合わせられない場合、`other` のみにある項目は `allOf` の要素に残る
    kept: set[object] = set()
    if not _is_mergeable(target, other):
        kept = _as_dict(other.get("properties")).keys() - _as_dict(target.get("properties")).keys()
    merged = [*names, *(name for name in added if name not in kept)]
    rest = [name for name in added if name in kept]
    return {"required": merged} if merged else {}, {"required": rest} if rest else {}


def _merge_items(
    target: dict[object, object], other: dict[object, object]
) -> tuple[dict[object, object], dict[object, object]]:
    """`prefixItems`・`items` を合わせ、合わせたキーと残りを返却する。"""
    # 片方のみが持つか、同じ値
    if not target or not other or _is_same(target, other):
        return {**target, **other}, {}
    # どちらかが `prefixItems` を持つ: `items` の対象の位置が変わるため、`other` を残す
    if "prefixItems" in target or "prefixItems" in other:
        return target, other
    return {"items": merge_schemas(target["items"], other["items"])}, {}


def _merge_groups(
    target: Mapping[object, object], other: Mapping[object, object]
) -> tuple[dict[object, object], dict[object, object]]:
    """そのほかの検査のキーを組ごとに追加し、値の異なる組は残りにして返却する。"""
    merged: dict[object, object] = {}
    rest: dict[object, object] = {}
    grouped = {key for group in _KEYWORD_GROUPS for key in group}
    singles = [(str(key),) for key in other if key not in grouped | _SEPARATE_KEYWORDS]
    for group in (*_KEYWORD_GROUPS, *singles):
        mine = _pick(target, group)
        theirs = _pick(other, group)
        # `target` が組のキーを持たない: そのまま追加する
        if not mine:
            merged.update(theirs)
        elif theirs and not _is_same(mine, theirs):
            # 値が異なる: 1 つのキーに両方を入れられないため残す
            rest.update(theirs)
    return merged, rest
