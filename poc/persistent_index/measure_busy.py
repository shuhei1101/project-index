"""No.4: 保存した結果が無い ai-monitor のワークツリー 30 個を続けて読み込む間の、ほかの配信元の検索の時間を計測する。"""
import sys, random, collections
from server import *
mode, port = sys.argv[1], int(sys.argv[2]); os.environ["POC_SALT"] = f"ai-monitor:{time.time():.0f}"
calls = json.load(open("/tmp/poc-413/queries.json"))["calls"]; roots = {r[0]: r[1] for r in json.loads((OUT / "state/sources.json").read_text())}
fix = lambda v: json.loads(v) if isinstance(v, str) and v[:1] in "[{" else v
pool = [(c["args"]["source"], {k: fix(v) for k, v in c["args"].items() if k in ("filter", "view", "fields", "snippets", "limit", "group_by")}) for c in calls if isinstance(c["args"].get("source"), str) and c["args"]["source"] in roots and c["args"]["source"] != "ai-monitor"]
random.Random(413).shuffle(pool)
s = Server(mode, port); s.wait(); time.sleep(5)
for sid in {p[0] for p in pool}: s.call("search_docs", timeout=200, source=sid, cwd="/tmp/poc-413/none", outside_scope=True, limit=1)
trees = [str(p) for p in sorted((OUT / "repo/ai-monitor/.claude/worktrees").iterdir()) if (p / "project-index.yaml").exists()][:30]
busy = True; loaded = []
def load():
    global busy
    for w in trees:
        while True:
            sec, kind, _ = s.call("search_docs", timeout=120, source="ai-monitor", cwd=w, worktree=w, limit=1)
            loaded.append((sec, kind))
            if kind == "ok": break
    busy = False
out = []; position = iter(pool)
def client():
    for sid, q in position_locked():
        t = s.call("search_docs", source=sid, cwd="/tmp/poc-413/none", outside_scope=True, **q)
        if busy: out.append((t[0], t[1], sid))
        else: return
        time.sleep(0.1)
lock = threading.Lock()
def position_locked():
    while True:
        with lock: item = next(position, None)
        if item is None: return
        yield item
started = time.monotonic(); threads = [threading.Thread(target=load)] + [threading.Thread(target=client) for _ in range(4)]; [t.start() for t in threads]; [t.join() for t in threads]
v = [x[0] for x in out]
print(f"{mode} 読み込み {len(trees)} 個 {time.monotonic() - started:.0f}s 結果={dict(collections.Counter(k for _, k in loaded))} その間の検索 n={len(v)} p50={pct(v,.5):.2f} p90={pct(v,.9):.2f} max={max(v, default=0):.1f} {dict(collections.Counter(x[1] for x in out))} load={os.getloadavg()[0]:.0f}")
s.stop()
