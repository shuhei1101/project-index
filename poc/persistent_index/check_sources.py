"""複製した全ての配信元で、文書の全ての項目と、実際の検索の条件の結果が A と一致するかを確認する（No.1）。"""
import sys, json, random
from parity import *
ids = sys.argv[1].split(","); limit = int(sys.argv[2])
state = "src-" + ids[0]
need = {"knowledge", "alias-inject", "rule-inject"}
a, b = pair(state, only=set(ids) | need)
from project_index.features.access.service import resolve_read_targets
calls = json.load(open("/tmp/poc-413/queries.json"))["calls"]
total = bad = 0
def fix(v):
    return json.loads(v) if isinstance(v, str) and v[:1] in "[{" else v
for sid in ids:
    source = a.registry.get_for_docs(sid); root = str(source.root)
    outside = str(OUT / "none")
    places = [("作業ツリー", dict(cwd=root, **({"worktree": root} if "/worktrees/" in root and source.root == source.repo_root else {}))), ("既定のリビジョン", dict(cwd=outside, outside_scope=True))]
    for label, args in places:
        t = lambda h: resolve_read_targets(registry=h.registry, source=sid, **args)[0]
        t0 = time.time()
        try: old = a.store.load(t(a))
        except Exception as e: print(sid, label, "A が読めない", type(e).__name__, str(e)[:100]); continue
        b.store.load(t(b)); c = restart(b, state)
        for name, h in (("初回", b), ("再起動の後", c)):
            diffs = compare_loads(old, h.store.load(t(h))); total += len(old.documents)
            if diffs: bad += len(diffs); print("NG", sid, label, name, len(diffs), diffs[:3])
        print(sid, label, "文書", len(old.documents), "問題", len(old.problems), "重なり", len(old.duplicates), f"{time.time()-t0:.0f}s", flush=True)
        seen = {}; 
        for call in calls:
            q = {k: fix(v) for k, v in call["args"].items() if k in ("filter", "fields", "order_by", "snippets", "group_by", "view", "limit", "sections", "term", "include_excluded", "lines", "max_chars", "exclude_fields")}
            if call["args"].get("source") in (sid, "*") or (call["args"].get("source") is None and f"/{sid}" in (call["cwd"] or "")): seen[json.dumps(q, sort_keys=True, ensure_ascii=False)] = q
        body = [q for k, q in seen.items() if '"body"' in k or '"*"' in k]; rest = [q for k, q in seen.items() if q not in body]
        random.seed(413); picked = random.sample(body, min(limit, len(body))) + random.sample(rest, min(limit, len(rest)))
        ng = n = 0
        for q in picked:
            if not isinstance(q.get("limit", 1), int): q.pop("limit")
            try: x = search(a, source=sid, **args, **q)
            except Exception: continue
            y = search(c, source=sid, **args, **q); n += 1
            if x != y: ng += 1; print("NG 検索", sid, label, json.dumps(q, ensure_ascii=False)[:200], str(x)[:150], str(y)[:150]) if ng < 4 else None
        total += n; bad += ng
        print("   検索", n, "本文", min(limit, len(body)), "不一致", ng, flush=True)
print("結果", ids, "確認", total, "不一致", bad, f"rss={rss_mb():.0f}")
