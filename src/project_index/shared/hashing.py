"""内容のハッシュ（文書のバージョンと、解析結果の鍵）。"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Sequence

VERSION_LENGTH = 6


def content_hash(data: str | bytes) -> str:
    """内容の SHA-256 の先頭 VERSION_LENGTH 桁を返す。"""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()[:VERSION_LENGTH]


def value_hash(value: object) -> str:
    """項目の値を正規化した JSON にしてハッシュを取る。"""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return content_hash(text)


def blob_sha(data: bytes) -> str:
    """Git の blob と同じ計算の SHA-1 を返却する。"""
    # Git のオブジェクトの名前と同じ値にするため SHA-1 を使用する（改ざんの検知には使用しない）
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def typed_hash(value: object) -> str:
    """型・キーの順・値の共有のどれかが違う値を、別のハッシュにする。"""
    parts: list[bytes] = []
    _append_typed(value, parts, {})
    return hashlib.sha256(b"".join(parts)).hexdigest()


def _append_typed(value: object, parts: list[bytes], seen: dict[int, int]) -> None:
    """値の型の名前と、長さを付けた値を `parts` に続ける（`seen` は出たオブジェクトの番号）。"""
    if isinstance(value, dict | list | tuple | set | date):
        # 同じオブジェクトの 2 回目: 何番目に出たオブジェクトかの番号のみを続ける
        number = seen.get(id(cast("object", value)))
        if number is not None:
            parts.append(b"ref:%d;" % number)
            return
        seen[id(cast("object", value))] = len(seen)
    name = type(cast("object", value)).__name__.encode()
    children: list[object] = []
    if isinstance(value, dict):
        entries = cast("dict[object, object]", value)
        children.extend(child for item in entries.items() for child in item)
        parts.append(b"%b:%d;" % (name, len(entries)))
    elif isinstance(value, list | tuple):
        children.extend(cast("Sequence[object]", value))
        parts.append(b"%b:%d;" % (name, len(children)))
    elif isinstance(value, set):
        # 集合は並びを持たないため、要素ごとのハッシュを昇順に並べる
        hashes = sorted(typed_hash(item) for item in cast("set[object]", value))
        parts.append(b"%b:%d;%b" % (name, len(hashes), "".join(hashes).encode()))
    else:
        raw = (value if isinstance(value, str) else repr(value)).encode("utf-8", "surrogatepass")
        parts.append(b"%b:%d;%b" % (name, len(raw), raw))
    for child in children:
        _append_typed(child, parts, seen)
