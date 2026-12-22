"""No.6: NFR-28 の負荷（12 クライアント・ワークツリー 40・配信元ごとに commit 30）で、RSS の最大・応答・48 秒を超えた割合を計測する。"""
import sys, random, hashlib, subprocess, collections
from server import *
mode, port, duration = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
rows = json.loads((OUT / "state/sources.json").read_text())
jobs = []
for repo in sorted((OUT / "repo").iterdir()):
    ids = [r[0] for r in rows if r[1].startswith(f"{repo}/") and r[2]]
    if not ids: continue
    trees = [p for p in sorted((repo / ".claude/worktrees").iterdir()) if (p / "project-index.yaml").exists()]
    jobs += [("worktree", ids[0], str(p)) for p in trees[:30]]
    shas = subprocess.run(["git", "-C", str(repo), "log", "--first-parent", "-30", "--format=%H", "develop"], capture_output=True, text=True).stdout.split()
    jobs += [("ref", i, s) for i in ids for s in shas]
jobs += [("default", r[0], "") for r in rows if r[2]]
print("要求の種類", collections.Counter(j[0] for j in jobs), flush=True)
s = Server(mode, port); s.wait(); time.sleep(3)
rng = random.Random(399); lock = threading.Lock(); queue = []; done = []; end = time.monotonic() + duration; peak = [0.0]; loads = []; stop = False
def next_job():
    with lock:
        if not queue: queue.extend(rng.sample(jobs, len(jobs)))
        return None if stop or time.monotonic() > end else queue.pop()
def client():
    while (job := next_job()) is not None:
        kind, sid, where = job
        if kind == "ref":
            t = time.monotonic(); result = "ok"; text = ""
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/sources/{sid}/docs?ref={where}&common_keys=true", timeout=300) as r: text = r.read().decode()
            except Exception as e: result = "http" if getattr(e, "code", None) else "timeout"
            sec = time.monotonic() - t
        elif kind == "worktree": sec, result, text = s.call("search_docs", timeout=300, source=sid, worktree=where, cwd=where, group_by="kind", format="json")
        else: sec, result, text = s.call("search_docs", timeout=300, source=sid, cwd="/tmp/poc-413/none", outside_scope=True, group_by="kind", format="json")
        with lock: done.append({"job": job, "sec": sec, "result": result, "hash": hashlib.sha256(text.encode()).hexdigest()[:16]})
threads = [threading.Thread(target=client) for _ in range(12)]
base = s.tree(); [t.start() for t in threads]
while any(t.is_alive() for t in threads):
    peak[0] = max(peak[0], s.tree()); loads.append(os.getloadavg()[0])
    available = int(open("/proc/meminfo").read().split("MemAvailable:")[1].split()[0]) / 1024
    if available < 3000 and not stop: stop = True; print(f"端末の空き {available:.0f}MB で打ち切り", flush=True)
    time.sleep(1)
v = [d["sec"] for d in done]
print(f"{mode} 件数={len(done)} 起動の後の rss={base:.0f} 最大={peak[0]:.0f}MB p50={pct(v,.5):.2f} p90={pct(v,.9):.2f} max={max(v):.1f} 48秒超={sum(x > 48 for x in v)} 結果={dict(collections.Counter(d['result'] for d in done))} load={min(loads):.0f}-{max(loads):.0f}")
logs = [json.loads(l)["msg"] for l in open(s.state / "logs/project-index.log") if "稼働中の記録" in l]
print("稼働中の記録", logs[-3:])
(OUT / f"state/load-{mode}.json").write_text(json.dumps(done)); s.stop()
