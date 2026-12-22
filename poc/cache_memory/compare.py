"""PoC: 2 つの load.jsonl を、同じ要求の組で比べる（所要時間・48 秒を超えた件数・応答のハッシュの一致）。"""
import collections, json, statistics as st, sys
def rows(n):
    return [json.loads(l) for l in open(f"/tmp/pi-poc399/out/{n}/load.jsonl")]
def key(r): return (r["kind"], r["source"], r.get("ref") or r.get("worktree"))
a, b = rows(sys.argv[1]), rows(sys.argv[2])
for n, r in ((sys.argv[1], a), (sys.argv[2], b)):
    secs = sorted(x["sec"] for x in r)
    print(n, "件数", len(r), "状態", dict(collections.Counter(str(x["status"]) for x in r)), "読み込み中", sum(bool(x.get("loading")) for x in r),
          "p50", secs[len(secs)//2], "p95", secs[int(len(secs)*.95)], "max", secs[-1], ">48秒", sum(s > 48 for s in secs))
ha = {key(x): x["hash"] for x in a if x["status"] == 200 and not x["error"]}
pairs = [(ha[key(x)], x["hash"], key(x)) for x in b if x["status"] == 200 and not x["error"] and key(x) in ha]
print("同じ要求", len(pairs), "ハッシュの一致", sum(p[0] == p[1] for p in pairs))
print([p[2] for p in pairs if p[0] != p[1]][:5])
m = min(max(x["t"] for x in a), max(x["t"] for x in b))
for n, r in ((sys.argv[1], a), (sys.argv[2], b)):
    w = [x for x in r if x["t"] <= m]
    print(n, f"開始から {m:.0f} 秒まで", len(w), "件", ">48秒", sum(x["sec"] > 48 for x in w), "p50", st.median(x["sec"] for x in w))
