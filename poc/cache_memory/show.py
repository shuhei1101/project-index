"""PoC: breakdown.jsonl を 1 段階 1 行で表示する。"""
import json, sys
for line in open(sys.argv[1]):
    try:
        d = json.loads(line)
    except json.JSONDecodeError:
        print('（計測の途中でサーバーが打ち切られた）', line[:40]); continue
    r = d["r"]; extra = {}
    if d["step"] == "walk":
        extra = {"total": r["total_mb"], **{k: v["mb"] for k, v in r["kinds"].items()}}
        extra["owners"] = {k: {o: (x["mb"], x["entries"]) for o, x in v["owners"].items() if x["mb"] > 20} for k, v in r["kinds"].items()}
    elif d["step"] == "census": extra = {"total": r["total_mb"], **r["mb"]}
    elif d["step"] == "pymalloc": extra = [l for l in r["text"] if "arenas *" in l or "unused pools" in l or "in available" in l]
    elif d["step"] == "budget": extra = r["budget"]
    print(d["step"], "rss=", r["rss_mb"], extra)
