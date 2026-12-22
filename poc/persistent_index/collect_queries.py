"""エージェントの会話の記録から、search_docs の引数と待ち時間・エラーを集める（結果はリポジトリに含めない）。"""
import json, os, sys, glob, collections, statistics as st
from datetime import datetime, timezone
since = sys.argv[1]; until = sys.argv[2] if len(sys.argv) > 2 else "9999"
out = {"calls": []}; stat = collections.defaultdict(list); errors = collections.Counter()
cut = datetime.fromisoformat(since).timestamp()
files = {os.path.realpath(f) for d in glob.glob(os.path.expanduser("~/.claude*/projects")) for f in glob.glob(d + "/**/*.jsonl", recursive=True) if os.path.getmtime(f) > cut}
seen = set()
for f in files:
    pending = {}
    for line in open(f, errors="replace"):
        if "project-index__" not in line and "tool_result" not in line: continue
        try: row = json.loads(line)
        except ValueError: continue
        ts = row.get("timestamp", ""); content = (row.get("message") or {}).get("content")
        if not isinstance(content, list): continue
        for b in content:
            if not isinstance(b, dict): continue
            if b.get("type") == "tool_use" and "project-index_project-index__" in b.get("name", ""):
                pending[b["id"]] = (b["name"].rsplit("__", 1)[1], ts, b.get("input"), row.get("cwd"))
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in pending and b["tool_use_id"] not in seen:
                tool, start, args, cwd = pending.pop(b["tool_use_id"]); seen.add(b["tool_use_id"])
                if not (since <= start < until): continue
                sec = (datetime.fromisoformat(ts) - datetime.fromisoformat(start)).total_seconds()
                stat[tool].append(sec); text = json.dumps(b.get("content"), ensure_ascii=False)[:3000]
                if b.get("is_error"):
                    kind = "loading" if "読み込み中です" in text else "timeout" if "timed out" in text else "other"
                    errors[tool, kind] += 1
                if tool == "search_docs": out["calls"].append({"args": args, "cwd": cwd, "sec": sec})
def pct(v, p): v = sorted(v); return v[min(len(v) - 1, int(len(v) * p))]
print(len(files), "files")
for tool, v in sorted(stat.items(), key=lambda x: -len(x[1])):
    print(f"{tool:18} n={len(v)} p50={st.median(v):.1f} p90={pct(v,.9):.1f} max={max(v):.1f} sum={sum(v)/60:.0f}min", {k[1]: n for k, n in errors.items() if k[0] == tool})
json.dump(out, open("/tmp/poc-413/queries.json", "w"), ensure_ascii=False)
