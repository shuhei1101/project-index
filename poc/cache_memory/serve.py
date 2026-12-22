"""PoC: `project-index serve` を起動し、同じプロセスに計測用の HTTP（ポート + 1）と RSS の記録を追加する。

GET /stats … RSS・種類ごとの件数 / GET /walk … 要素をたどって合計した大きさ（種類と配信元ごと）
GET /drop?kinds=a,b … 指定した種類を破棄 / GET /gc / GET /trim / GET /pymalloc / GET /estimate
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import project_index.main as main_module
from project_index.features.sources import row_check, schema_ref, source_at

HOLDER: dict[str, object] = {}
RSS_LIMIT_MB = int(os.environ.get("PI_POC_RSS_LIMIT_MB", "8192"))
KINDS = ("file", "revision", "walks", "dates", "schema", "sqlite", "source_at", "resolved", "checked", "validator")


def rss_mb() -> float:
    with open("/proc/self/statm", encoding="ascii") as statm:
        return int(statm.read().split()[1]) * 4096 / 1024 / 1024


def groups() -> dict[str, dict[str, list[object]]]:
    """種類 → 配信元（か作業ツリー）→ 保持しているオブジェクト。"""
    store = HOLDER["handlers"].store  # type: ignore[attr-defined]
    checker = HOLDER["handlers"].checker  # type: ignore[attr-defined]
    out: dict[str, dict[str, list[object]]] = {kind: {} for kind in KINDS}

    def add(kind: str, owner: str, value: object) -> None:
        out[kind].setdefault(owner, []).append(value)

    for key, value in list(store._file_cache._files.items()):
        owner = value[2][0].source_id if value[2] else "(文書なし)"
        add("file", owner, (key, value))
    add("file", "(索引)", [store._file_cache._seen_keys, store._file_cache._keys_by_path])
    revision = store._revision_cache
    for key, value in list(revision._revision_files.items()):
        add("revision", key[1], (key, value))
    for group, loads in list(store._revision_loads._revision_loads.items()):
        add("revision", group[1], loads._items)
    add("revision", "(tree)", [revision._trees._items, revision._collected])
    for root, walk in list(store._worktree_walks._worktrees._items.items()):
        add("walks", str(root).split("/repo/")[-1].split("/")[0], (root, walk))
    for key, value in list(store._dates_cache._dates.items()):
        add("dates", str(key[0]).split("/repo/")[-1].split("/")[0], (key, value))
    schema = store._schema_cache
    add("schema", "(file)", schema._schemas)
    add("schema", "(revision)", schema._revision_schemas)
    add("schema", "(startup)", schema._startup_schemas)
    add("sqlite", "(all)", store._sqlite_rows._entries)
    for key, value in list(source_at._SOURCE_AT_CACHE.items()):
        add("source_at", key[0], (key, value))
    add("resolved", "(all)", schema_ref._resolved)
    add("checked", "(all)", row_check._checked)
    add("validator", "(all)", checker._read_cache)
    return out


SKIP = (type, type(os), type(rss_mb), type(len), threading.Thread, type(threading.Lock()), type(threading.RLock()))


def walk_size(roots: list[object], seen: set[int]) -> tuple[int, int]:
    """参照先を全てたどって大きさを合計する（`id` で重複を除く）。"""
    total = 0
    count = 0
    stack = list(roots)
    while stack:
        item = stack.pop()
        if id(item) in seen or isinstance(item, SKIP):
            continue
        seen.add(id(item))
        total += sys.getsizeof(item)
        count += 1
        if not isinstance(item, (str, bytes, int, float)) and item is not None:
            stack.extend(gc.get_referents(item))
    return total, count


def walk() -> dict[str, object]:
    seen: set[int] = set()
    # 起動時から保持する配信元の設定は、キャッシュに含めない
    walk_size([HOLDER["handlers"].registry._snapshot], seen)  # type: ignore[attr-defined]
    result: dict[str, object] = {}
    total = 0
    for kind, owners in groups().items():
        rows = {}
        for owner, values in owners.items():
            size, count = walk_size(values, seen)
            rows[owner] = {"mb": round(size / 1048576, 1), "entries": len(values), "objects": count}
            total += size
        result[kind] = {"mb": round(sum(r["mb"] for r in rows.values()), 1), "owners": rows}
    return {"total_mb": round(total / 1048576, 1), "kinds": result}


def in_child(work: Callable[[], dict[str, object]]) -> dict[str, object]:
    """fork した子で計測し、`seen` の集合などのメモリを親のプロセスに残さない。"""
    gc.freeze()
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        with os.fdopen(write, "wb") as out:
            out.write(json.dumps(work(), ensure_ascii=False).encode())
        os._exit(0)
    os.close(write)
    with os.fdopen(read, "rb") as source:
        data = source.read()
    os.waitpid(pid, 0)
    gc.unfreeze()
    return json.loads(data)


def drop(kinds: list[str]) -> None:
    store = HOLDER["handlers"].store  # type: ignore[attr-defined]
    checker = HOLDER["handlers"].checker  # type: ignore[attr-defined]
    actions = {
        "file": store._file_cache.clear,
        "revision": lambda: (
            store._revision_cache._revision_files.clear(),
            store._revision_cache._trees.clear(),
            store._revision_cache._collected.clear(),
            store._revision_loads._revision_loads.clear(),
        ),
        "walks": store._worktree_walks.clear,
        "dates": store._dates_cache.clear,
        "schema": store._schema_cache.clear,
        "sqlite": store._sqlite_rows._entries.clear,
        "source_at": source_at._SOURCE_AT_CACHE.clear,
        "resolved": schema_ref._resolved.clear,
        "checked": row_check._checked.clear,
        "validator": checker.clear,
    }
    for kind in kinds:
        actions[kind]()


def pymalloc() -> dict[str, object]:
    """`sys._debugmallocstats()` の標準エラーの出力から、arena と未使用の領域を取り出す。"""
    with tempfile.TemporaryFile() as out:
        saved = os.dup(2)
        os.dup2(out.fileno(), 2)
        try:
            sys._debugmallocstats()
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        out.seek(0)
        text = out.read().decode(errors="replace")
    return {"text": [line for line in text.splitlines() if "bytes" in line or "arena" in line]}


class Control(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None: ...

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        started = time.perf_counter()
        body: dict[str, object] = {}
        match url.path:
            case "/stats":
                body["counts"] = {k: {o: len(v) for o, v in g.items()} for k, g in groups().items()}
            case "/rss":
                body["running"] = HOLDER["handlers"].slots.counts()  # type: ignore[attr-defined]
            case "/census":
                # GC が追う全てのオブジェクトから参照できるものを、型ごとの大きさで合計する
                seen: set[int] = set()
                sizes: Counter[str] = Counter()
                stack: list[object] = gc.get_objects()
                while stack:
                    item = stack.pop()
                    if id(item) in seen:
                        continue
                    seen.add(id(item))
                    sizes[type(item).__name__] += sys.getsizeof(item, 0)
                    if not gc.is_tracked(item):
                        stack.extend(gc.get_referents(item))
                    else:
                        stack.extend(o for o in gc.get_referents(item) if not gc.is_tracked(o))
                body["mb"] = {k: round(v / 1048576, 1) for k, v in sizes.most_common(12)}
                body["total_mb"] = round(sum(sizes.values()) / 1048576, 1)
            case "/walk":
                body.update(in_child(walk))
            case "/drop":
                drop(query["kinds"][0].split(","))
            case "/gc":
                body["collected"] = gc.collect()
            case "/trim":
                body["trimmed"] = ctypes.CDLL("libc.so.6").malloc_trim(0)
            case "/pymalloc":
                body.update(pymalloc())
            case "/types":
                body["types"] = Counter(type(o).__name__ for o in gc.get_objects()).most_common(12)
            case "/budget":
                budget = getattr(HOLDER["handlers"].store, "budget", None)  # type: ignore[attr-defined]
                body["budget"] = None if budget is None else budget.report()
        body["rss_mb"] = round(rss_mb(), 1)
        body["sec"] = round(time.perf_counter() - started, 3)
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def sample_rss(path: str) -> None:
    started = time.time()
    with open(path, "a", buffering=1, encoding="ascii") as out:
        while True:
            now = rss_mb()
            out.write(f"{time.time() - started:.1f},{now:.0f}\n")
            with open("/proc/meminfo", encoding="ascii") as meminfo:
                available = int(meminfo.read().split("MemAvailable:")[1].split()[0]) / 1024
            # 端末の空きが 3 GB を切るか RSS の上限を超えたら打ち切る
            if now > RSS_LIMIT_MB or available < 3072:
                out.write(f"limit available={available:.0f}\n")
                os._exit(9)
            time.sleep(1)


def main() -> None:
    original = main_module.build_handlers

    def patched(*args: object, **kwargs: object) -> object:
        HOLDER["handlers"] = original(*args, **kwargs)  # type: ignore[arg-type]
        return HOLDER["handlers"]

    main_module.build_handlers = patched  # type: ignore[assignment]
    port = int(os.environ["PROJECT_INDEX_PORT"])
    control = ThreadingHTTPServer(("127.0.0.1", port + 1), Control)
    threading.Thread(target=control.serve_forever, daemon=True).start()
    threading.Thread(target=sample_rss, args=(os.environ["PI_POC_RSS_CSV"],), daemon=True).start()
    raise SystemExit(main_module.run_serve(argparse.Namespace()))


if __name__ == "__main__":
    main()
