"""書き込みの計測の対象（配信元ごとに 1 つの文書）を選ぶ。"""
import json
from common import *
os.environ["POC_STORE"] = str(OUT / "state/serve-B/parse.sqlite3")
from project_index.features.access.service import resolve_read_targets
ids = [r[0] for r in json.loads((OUT / "state/writes.json").read_text())]
h = handlers("writes", only=ids, fresh=True); out = []
for s in h.registry.served():
    if s.id not in ids: continue
    for d in h.store.load(resolve_read_targets(registry=h.registry, source=s.id, cwd=str(s.root))[0]).documents:
        t = s.table(d.kind); col = t.column("description"); v = d.data.get(col) if "." not in col and "[" not in col else None
        if t.is_writable and d.record_index is None and isinstance(v, str) and 5 < len(v) < 200 and "\n" not in v and d.body.count(v) == 1:
            out.append((s.id, str(s.root), d.id, (col, v), d.path)); break
(OUT / "state/writes.json").write_text(json.dumps(out, ensure_ascii=False)); print(len(out))
