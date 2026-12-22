"""起こりにくい条件を全て持つ小さな配信元で、応答の一致（No.1）と内容の反映（No.2）を確認する。"""
import subprocess, shutil, itertools, json, unicodedata
from parity import *
import common
from pathlib import Path
base = OUT / "edge"; shutil.rmtree(base, ignore_errors=True); repo = base / "repo"; (repo / "docs/a").mkdir(parents=True)
def w(p, t, root=None):
    f = (root or repo) / p; f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(t if isinstance(t, bytes) else t.encode()); return f
def git(*a, cwd=repo): return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
schema = "type: object\nproperties:\n  id: {type: string}\n  name: {type: string}\n  tags: {type: array, items: {type: string}}\n  day: {type: string, format: date}\n  flag: {type: boolean}\n  n: {type: number}\n  body: {type: string}\n"
w("schema.yaml", schema)
w("files.schema.yaml", "type: object\nproperties:\n  files:\n    type: array\n    items:\n      type: object\n      properties:\n        path: {type: string}\n        name: {type: string}\n")
CONF = """version: '3'
name: edge
default_ref: main
worktrees: ['.wt/*']
documents:
- {id: doc, title: 文書, paths: ['docs/**/*.yaml'], exclude: ['*.skip.yaml', 'docs/no/**'], schema: schema.yaml}
- {id: files, title: ファイル, paths: ['files.yaml'], records: files, body_file: path, schema: files.schema.yaml, metadata: {id: path}}
- {id: rec, title: 要素, paths: ['rec.yaml'], records: items, schema: schema.yaml}
"""
w("project-index.yaml", CONF)
same = "tags: [x]\nbody: 同じ内容\n"
w("docs/a/same1.yaml", same); w("docs/a/same2.yaml", same)
w("docs/types.yaml", "id: types\nname: 型\nday: 2026-01-02\nat: 2026-01-02T03:04:05Z\nflag: true\nn: 1.50\n1: int\n2.5: float\nnull: none\ntrue: b\nnan: .nan\nbig: 12345678901234567890\nbin: !!binary aGVsbG8=\nanchor: &a [1, 2]\nref: *a\nset: !!set {p, q}\n")
w("docs/dup1.yaml", "id: dup\nname: 先\nbody: アアア\n"); w("docs/dup2.yaml", "id: dup\nname: 後の文書\nbody: イイイ\n")
w("docs/kana.yaml", "id: kana\nname: 結合\nbody: 設定ファイルか\u3099ＡＢＣ（全角）ﾊﾝｶｸ Straße\n")
w("docs/crlf.yaml", b"id: crlf\r\nname: CRLF\r\nbody: |\r\n  one\r\n  two\r\n")
w("docs/bad.yaml", "id: [\n"); w("docs/list.yaml", "- 1\n"); w("docs/utf.yaml", b"id: \xff\xfe\n"); w("docs/empty.yaml", "")
w("docs/x.skip.yaml", "id: skip\n"); w("docs/no/n.yaml", "id: no\n"); w("docs/flag.yaml", "id: flagged\nname: 指定\n"); w("docs/skipw.yaml", "id: skipw\nname: 指定2\n")
w("body/one.txt", "本文 1\nwork_pr_max\n"); w("body/crlf.txt", b"a\r\nb\r"); w("body/bin.txt", b"\xff\x00")
w("files.yaml", "files:\n- {path: body/one.txt, name: 一}\n- {path: body/crlf.txt}\n- {path: body/missing.txt}\n- {path: ../outside.txt}\n- {path: body/bin.txt}\n- {name: 本文なし}\n- 3\n- {path: body/late.txt}\n")
w("rec.yaml", "items:\n- {id: r1, name: 要素1, body: 値}\n- {name: 番号なし, day: 2026-05-05}\n- text\n")
(repo / "docs/link.yaml").symlink_to("a/same1.yaml"); (repo / "docs/dirlink").symlink_to("a")
w(".gitignore", "docs/ignored/\n")
git("init", "-q", "-b", "main"); git("config", "user.email", "a@b"); git("config", "user.name", "a"); git("add", "."); git("commit", "-qm", "1")
wt = repo / ".wt/one"; git("worktree", "add", "-q", "-b", "one", str(wt))
conf = {"version": "1", "clone": str(repo), "sources": [{"id": "edge", "config": [str(repo / "project-index.yaml")], "scope": {"write": ["/**"]}}]}
disk = base / "disk"; shutil.copytree(repo, disk, symlinks=True, ignore=shutil.ignore_patterns(".git", ".wt"))
conf["sources"].append({"id": "disk", "config": [str(disk / "project-index.yaml")], "scope": {"write": ["/**"]}, "storage": {"type": "disk"}})
common.OUT = base; (base / "settings.yaml").write_text(json.dumps(conf)); import parity; parity.OUT = base
(base / "state").mkdir()
a, b = pair("edge")
from project_index.features.access.service import resolve_read_targets
fails = 0; checks = 0
QUERIES = [None]
vals = ["同じ", "同", "ァイルか", "abc", "全角", "(全角)", "ハンカク", "strasse", "true", "2026", "work_pr_max", "id: dup", "イイイ", "one", "\u0000", "1"]
leaf = [dict(field=f, op=o, values=[v], **k) for f in ("body", "*", "name", "tags", "id", "day", "flag", "n", "@path", "@sections", "@chars", "created") for o in (("contains", "eq", "prefix", "suffix", "not_contains", "ne") if f in ("body", "*") else ("contains", "eq", "ne")) for v in vals[:: 1 if f in ("body", "*") else 8] for k in ({}, {"case_sensitive": True})]
QUERIES += leaf
QUERIES += [dict(field="body", op="regex", values=["ＡＢ|id"]), dict(field="body", op="regex", values=["^two$"]), dict(field="@path", op="glob", values=["docs/a/*"]), dict(field="@chars", op="gt", values=["30"]), dict(field="day", op="gte", values=["2026-02-01"]), dict(field="flag", op="exists"), dict(field="name", op="not_exists"), dict(field="body", op="contains", values=["同じ", "内容"], match="all"), dict(field="*", op="contains", values=["同じ", "結合"])]
c = lambda f, v, op="contains": dict(field=f, op=op, values=[v])
QUERIES += [{"and": [c("body", "name"), {"or": [c("*", "先"), c("*", "結合")]}]}, {"or": [c("body", "同じ"), c("flag", "true", "eq")]}, {"not": c("body", "同じ")}, {"and": [{"not": c("*", "同じ")}, c("body", "id")]}, {"or": [{"and": [c("body", "id"), c("body", "name")]}, {"not": c("body", "name")}]}]
def check(label, queries=False):
    global fails, checks
    for source, args in (("edge", dict(cwd=str(wt), worktree=str(wt))), ("edge", dict(cwd=str(repo), ref="main")), ("edge", dict(cwd=str(repo))), ("disk", dict(cwd=str(disk)))):
        t = lambda h: resolve_read_targets(registry=h.registry, source=source, **args)[0]
        if "ref" in args: a.store.caches.revision_loads._revision_loads.clear()
        for name, h in (("続けて", b), ("再起動の後", restart(b, "edge"))):
            if diffs := compare_loads(a.store.load(t(a)), h.store.load(t(h))):
                fails += 1; print("NG", label, name, source, args, diffs[:4])
            checks += 1
        print("  ", label, source, sorted(args), checks, fails, flush=True)
        if queries and source == "edge" and ("ref" in args or args["cwd"] == str(wt)):
            for q in QUERIES:
                for extra in (({},) if q in leaf else ({}, dict(order_by=[{"field": "name", "direction": "desc"}], fields=["@matches", "updated"]))):
                    req = dict(source=source, filter=q, limit=50, **args, **extra)
                    x, y = search(a, **req), search(b, **req); checks += 1
                    if x != y: fails += 1; print("NG 検索", label, source, q, extra, x, y) if fails < 12 else None
    print(label, "確認", checks, "不一致", fails, flush=True)
check("初回", queries=True)
# 内容の反映: どの変更の後も、次の要求が A と同じ結果を返す
import os as _os
def both(p, t):
    for root in (wt, repo, disk): w(p, t, root)
both("docs/dup1.yaml", "id: dup\nname: 書き換え\nbody: ウウウ\n"); check("未 commit の変更")
both("docs/new.yaml", "id: new\nname: 未追跡\n"); both("docs/ignored/i.yaml", "id: ignored\nname: 無視\n"); check("未追跡・Git が無視するファイル")
for root in (wt, repo, disk):
    f = root / "docs/a/same2.yaml"; st = f.stat(); f.write_text(same.replace("同じ", "違う")); _os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
for h in (a, b): h.store.caches.files.clear()
check("更新日時と大きさを保った書き換え（読み込みの記録が無い状態）")
both("body/late.txt", "後から\n"); check("本文のファイルの追加"); both("body/one.txt", "本文 2\n"); check("本文のファイルの変更")
for root in (wt, repo): git("update-index", "--assume-unchanged", "docs/flag.yaml", cwd=root); git("update-index", "--skip-worktree", "docs/skipw.yaml", cwd=root)
both("docs/flag.yaml", "id: flagged\nname: 変更後\n"); both("docs/skipw.yaml", "id: skipw\nname: 変更後2\n"); check("assume-unchanged・skip-worktree")
for root in (wt, repo, disk): (root / "docs/kana.yaml").unlink(); (root / "docs/list.yaml").rename(root / "docs/list2.yaml")
check("削除・改名"); git("add", "-A", cwd=wt); git("commit", "-qm", "2", cwd=wt); check("commit の後")
both("project-index.yaml", CONF.replace("exclude: ['*.skip.yaml', 'docs/no/**']", "exclude: ['docs/a/**']")); check("行の定義の変更")
new = repo / ".wt/two"; git("worktree", "add", "-q", "-b", "two", str(new), "one"); w("docs/dup2.yaml", "id: other\nname: 初回の参照の前の変更\n", new); wt = new
check("一度も参照していないワークツリーの未 commit の変更", queries=True)
print("結果", "合格" if not fails else "不合格", checks, "件")
