"""No.3: 起動の直後の、最初の write_docs（update）の所要時間を、書き込める全ての配信元で計測する。"""
import sys
from server import *
mode, port = sys.argv[1], int(sys.argv[2]); s = Server(mode, port); s.wait()
targets = json.loads((OUT / "state/writes.json").read_text())
from concurrent.futures import ThreadPoolExecutor
try:
    result = []
    for sid, root, doc, before in targets:
        value = f"計測 {mode} {time.time():.0f}"
        # 起動の後の最初の要求が書き込みになるように、検索をせずに呼ぶ
        args = dict(source=sid, cwd=root, **({"worktree": root} if "/.claude/worktrees/develop" in root and root.endswith("develop") else {}))
        op = {"op": "replace_text", "filter": {"field": "id", "op": "eq", "values": [doc]}, "fields": ["description" if False else "body"], "old": before, "new": before}
        sec, kind, text = s.call("write_docs", operations=[{"op": "update", "id": doc, "text_edits": [{"field": before[0], "old": before[1], "new": before[1] + "。"}]}], **args)
        result.append((sid, sec, kind)); print(f"{sid[:30]:30} {sec:6.2f}s {kind:8} {'' if kind == 'ok' else text[:160]!r}", flush=True)
    v = [x[1] for x in result if x[2] == "ok"]
    print(f"{mode} write n={len(v)}/{len(result)} p50={pct(v,.5):.2f} p90={pct(v,.9):.2f} max={max(v, default=0):.2f} load={os.getloadavg()[0]:.0f}")
finally: s.stop()
