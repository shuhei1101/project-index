"""ワークツリーの読み込みの内訳を、処理ごとに計測する。"""
import sys, cProfile, pstats, subprocess
from common import *
name = sys.argv[1]; state = sys.argv[2]
h = handlers(state, only=[name, "knowledge", "alias-inject", "rule-inject"], fresh="--fresh" in sys.argv)
from project_index.features.access.service import resolve_read_targets
def target(w): return resolve_read_targets(registry=h.registry, source=name, cwd=str(w), worktree=str(w))[0]
trees = [w for w in worktrees(name) if (w / 'project-index.yaml').exists()]
print(len(trees), [t.name for t in trees])
for i, w in enumerate(trees[:3]):
    t = target(w)
    prof = cProfile.Profile() if "--prof" in sys.argv and i == 1 else None
    with timed(f"cold {w.name}"):
        if prof: prof.enable()
        r = h.store.load(t)
        if prof: prof.disable()
    print("docs", len(r.documents), "problems", len(r.problems))
    if prof: pstats.Stats(prof).sort_stats("cumulative").print_stats(28)
    with timed("  warm"): h.store.load(t)
    if h.store.caches.files.store if hasattr(h.store.caches.files, 'store') else None: print('  stats', h.store.caches.files.store.stats)
