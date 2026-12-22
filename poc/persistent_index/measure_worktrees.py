"""No.5: ai-monitor のワークツリーを 5 個から 30 個に増やしたときの、検索の時間と RSS を計測する。"""
import sys, gc
mode = sys.argv[1]
import os
from common import *
if mode == "A": os.environ.pop("POC_STORE", None)
else: os.environ["POC_STORE"] = str(OUT / "state/worktrees.sqlite3")
from project_index.features.access.service import resolve_read_targets
from parity import search
h = handlers("worktrees-" + mode, only=["ai-monitor", "knowledge", "alias-inject", "rule-inject"], fresh=True)
trees = [w for w in worktrees("ai-monitor") if (w / "project-index.yaml").exists()]; trees = [t for t in trees if t.name != "develop"][:29]; trees.insert(0, OUT / "repo/ai-monitor/.claude/worktrees/develop")
Q = {"本文を照合しない": dict(filter={"field": "id", "op": "eq", "values": ["rule-comment"]}, view="full"), "本文 3 文字以上": dict(filter={"field": "body", "op": "contains", "values": ["稼働枠"]}), "本文 2 文字": dict(filter={"field": "body", "op": "contains", "values": ["稼働"]}), "本文 正規表現": dict(filter={"field": "body", "op": "regex", "values": ["work_pr_max|稼働枠"]})}
base = rss_mb(); total = 0; unique = set(); print(mode, "起動の後の rss", round(base), "ワークツリー", len(trees), flush=True)
for n, w in enumerate(trees, 1):
    args = dict(source="ai-monitor", cwd=str(w), worktree=str(w))
    t = time.perf_counter(); c = time.process_time()
    r = h.store.load(resolve_read_targets(registry=h.registry, **args)[0]); total += len(r.documents); unique |= {(d.path, d.record_index, d.version) for d in r.documents}
    first = (time.perf_counter() - t, time.process_time() - c)
    if n in (1, 2, 5, 10, 20, 30): print(f"{n:2} 個目の初回 wall={first[0]:.2f} cpu={first[1]:.2f}", flush=True)
    if n in (5, 30):
        gc.collect(); print(f"== {n} 個: 延べ {total} 件・重複なし {len(unique)} 件 rss の増加 {rss_mb() - base:.0f}MB 台帳 {h.store.caches.ledger.total / 2**20:.0f}MB load={os.getloadavg()[0]:.0f}")
        for label, q in Q.items():
            wall = []; cpu = []
            for i in range(9 if n == 30 else 9):
                v = trees[i % n]; t = time.perf_counter(); c = time.process_time(); search(h, **{**args, "cwd": str(v), "worktree": str(v)}, **q); wall.append(time.perf_counter() - t); cpu.append(time.process_time() - c)
            print(f"   {label}: wall 中央値 {sorted(wall)[4]:.3f} cpu 中央値 {sorted(cpu)[4]:.3f}", flush=True)
if mode != "A": print("保存先", sum(f.stat().st_size for f in (OUT / "state").glob("worktrees.sqlite3*")) // 2**20, "MB", h.store.caches.files.store.stats)
