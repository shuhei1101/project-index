"""No.3: 起動の直後の、最初の search_docs・write_docs の所要時間とエラーを、全ての配信元で計測する。"""
import sys
from server import *
mode, port, fresh = sys.argv[1], int(sys.argv[2]), "--fresh" in sys.argv
writes = "--writes" in sys.argv
import re
rows = json.loads((OUT / "state" / "sources.json").read_text())
s = Server(mode, port, fresh=fresh); up = s.wait(); print(f"{mode} 待ち受けまで {up:.1f}s load={os.getloadavg()[0]:.0f}", flush=True)
try:
    out = []
    for sid, root, is_git in rows:
        args = dict(source=sid, cwd=root)
        if is_git and "/.claude/worktrees/" in root and root.endswith("develop"): args["worktree"] = root
        sec, kind, text = s.call("search_docs", limit=1, **args); out.append(("作業ツリー", sid, sec, kind))
        line = f"{sid[:28]:28} 作業ツリー {sec:6.2f}s {kind:8}"
        if is_git:
            sec, kind, text = s.call("search_docs", limit=1, source=sid, cwd="/tmp/poc-413/none", outside_scope=True); out.append(("リビジョン", sid, sec, kind))
            line += f" リビジョン {sec:6.2f}s {kind}"
        print(line, flush=True)
    for label in ("作業ツリー", "リビジョン"):
        v = [x[2] for x in out if x[0] == label]; bad = {k: sum(x[3] == k for x in out if x[0] == label) for k in ("loading", "timeout", "error", "http", "rpc")}
        print(f"{mode} {label} n={len(v)} p50={pct(v,.5):.2f} p90={pct(v,.9):.2f} max={max(v):.2f} {bad}")
    print(f"rss={s.tree():.0f}MB load={os.getloadavg()[0]:.0f}")
finally: s.stop()
