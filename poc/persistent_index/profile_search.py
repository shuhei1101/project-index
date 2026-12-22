"""読み込み済みのワークツリーでの search_docs の時間を、条件の種類ごとに計測する。"""
import sys
from common import *
name = sys.argv[1]
h = handlers("search-" + name, only=[name, "knowledge", "alias-inject", "rule-inject"], fresh=True)
from project_index.features.search.service import search_docs
from project_index.features.search.types import SearchRequest
w = str(OUT / "repo" / name / ".claude/worktrees/develop")
C = lambda f, op, *v, **k: {"field": f, "op": op, "values": list(v), **k}
cases = {
  "id eq full": dict(filter=C("id", "eq", "rule-comment"), view="full"),
  "name contains": dict(filter=C("name", "contains", "レビュー")),
  "body contains 3+": dict(filter=C("body", "contains", "稼働枠")),
  "body contains 2": dict(filter=C("body", "contains", "稼働")),
  "body regex": dict(filter=C("body", "regex", "work_pr_max|稼働枠")),
  "* contains": dict(filter=C("*", "contains", "reconnect_mcp_servers")),
  "or name/body/tags": dict(filter={"or": [C("name", "contains", "差し戻し"), C("body", "contains", "差し戻し"), C("tags", "contains", "差し戻し")]}, snippets={"max_per_doc": 3}),
  "group_by tags": dict(group_by="tags"),
}
def run(case):
    return search_docs(SearchRequest(source=name, cwd=w, worktree=w, **case), registry=h.registry, store=h.store, checker=h.checker, seen=h.seen)
with timed("first"): run(cases["name contains"])
for label, case in cases.items():
    walls = []; cpus = []
    for _ in range(3):
        t = time.perf_counter(); c = time.process_time(); r = run(case)
        walls.append(time.perf_counter() - t); cpus.append(time.process_time() - c)
    print(f"{label:22} wall={sorted(walls)[1]:.3f} cpu={sorted(cpus)[1]:.3f} total={r.total_count}", flush=True)
print("rss", rss_mb())
