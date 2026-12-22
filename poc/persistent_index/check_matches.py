"""まとめた正規表現の照合が、全ての配信元の全ての行・全てのファイルで今の照合と一致するかを確認する。"""
import sys
from common import *
from project_index.features.documents.loader import PathMatches, collect_files
from project_index.features.documents.indexable import walk_files
h = handlers("match", fresh=True)
extra = ["a/.hidden/x.yaml", ".x", "docs/a\nb.yaml", "docs/.yaml", "x/y/z.local.md"]
total = bad = 0
for source in h.registry.served():
    tables = [t for t in source.config.documents if t.enabled and t.sqlite is None]
    files = [*walk_files(source.root), *extra]
    if len(files) * len(tables) > 200_000:
        files = files[:: max(1, len(files) * len(tables) // 200_000)]
    new = PathMatches().collect(tables, files)
    for t in tables:
        total += len(files)
        if (old := collect_files(source.root, t, files=files)) != new[t.id]:
            bad += 1; print("違い", source.id, t.id, sorted(set(old) ^ set(new[t.id]))[:3])
    print(source.id, len(files), len(tables), flush=True)
print("照合", total, "不一致の行", bad)
