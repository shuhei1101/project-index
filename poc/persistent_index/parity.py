"""A（変更前の読み込み）と B（保存した結果）の文書・検索の結果を比べる関数。"""
import os
from common import *

def deep(a, b, path=""):
    """値と型の違いを 1 つ返す（無ければ None）。"""
    if type(a) is not type(b): return f"{path}: {type(a).__name__} != {type(b).__name__}"
    if isinstance(a, dict):
        if [*a] != [*b] or [type(k) for k in a] != [type(k) for k in b]: return f"{path}: keys"
        return next((d for k in a if (d := deep(a[k], b[k], f"{path}.{k}"))), None)
    if isinstance(a, (list, tuple)):
        if len(a) != len(b): return f"{path}: len"
        return next((d for i, (x, y) in enumerate(zip(a, b)) if (d := deep(x, y, f"{path}[{i}]"))), None)
    return None if a == b or (a != a and b != b) else f"{path}: {str(a)[:60]!r} != {str(b)[:60]!r}"

FIELDS = ("id", "kind", "source_id", "path", "record_index", "data", "body", "body_path", "metadata", "version", "created", "updated")
def compare_loads(a, b):
    """読み込みの結果の違いを返す。"""
    diffs = []
    for name in ("documents", "duplicates"):
        x, y = getattr(a, name), getattr(b, name)
        if [d.id for d in x] != [d.id for d in y]: diffs.append(f"{name}: ID か順が違う {len(x)} {len(y)}"); continue
        for p, q in zip(x, y):
            for f in FIELDS:
                if d := deep(getattr(p, f), getattr(q, f), f"{p.id}.{f}"): diffs.append(d)
    if a.problems != b.problems: diffs.append(f"problems: {a.problems[:2]} != {b.problems[:2]}")
    return diffs

def pair(state, only=None):
    """A と B の部品を作る。"""
    os.environ.pop("POC_STORE", None); a = handlers(state + "-a", only=only, fresh=True)
    os.environ["POC_STORE"] = str(OUT / "state" / (state + "-b.sqlite3"))
    b = handlers(state + "-b", only=only, fresh=True)
    assert a.store.caches.files.store is None and b.store.caches.files.store is not None
    return a, b

def restart(b, state):
    """B の保持している結果を全て捨て、保存した結果のみから読む状態にする（再起動の後と同じ）。"""
    from project_index.features.documents.store import DocumentStore
    from project_index.features.validation.service import DocumentChecker
    import dataclasses
    store = DocumentStore(b.snapshots)
    return dataclasses.replace(b, store=store, checker=DocumentChecker(store, 30))

def search(h, **args):
    from project_index.features.search.service import search_docs
    from project_index.features.search.types import SearchRequest
    from project_index.shared.errors import ProjectIndexError
    try:
        r = search_docs(SearchRequest(**args), registry=h.registry, store=h.store, checker=h.checker, seen=h.seen)
    except ProjectIndexError as e: return ("error", type(e).__name__, str(e.message))
    return (r.total_count, [str(i) for i in r.items], r.notes, [str(g) for g in r.groups], r.next_cursor is not None)
