"""PoC: 配信元の作業ツリーを読み込み、たどって合計した大きさと本文の大きさから見積もりの倍率を求める。"""
import sys, threading
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from serve import walk_size
from project_index.features.documents.file_cache import FileCache
from project_index.features.documents.indexable import walk_files
from project_index.features.sources.assemble import assemble_source
from project_index.features.search.exclusion import search_exclude_violations
from project_index.shared.background import BackgroundGate
rows = []
for repo in sys.argv[1:]:
    root = Path(f"/tmp/pi-poc399/repo/{repo}/.claude/worktrees/develop")
    served, _, bad = assemble_source([root / "project-index.yaml"], source_id=repo, scope_read=["/**"], scope_write=["/**"], outside_read=True, root_override=root, exclusion_check=search_exclude_violations)
    files = list(walk_files(root)); cache = FileCache(BackgroundGate())
    for table in served.config.documents:
        if table.enabled and table.sqlite is None: cache.load_table(root, table, repo, {}, files)
    docs = [d for v in cache._files.values() for d in v[2]]
    seen: set[int] = set(); walk_size([served], seen)
    size, objects = walk_size(list(cache._files.items()), seen)
    body = sum(sys.getsizeof(d.body) for d in docs)
    yaml = sum(sys.getsizeof(d.body) for d in docs if d.body_path is None)
    print(f"{repo} files={len(cache._files)} docs={len(docs)} body={body/1e6:.1f}MB yaml={yaml/1e6:.1f}MB walk={size/1e6:.1f}MB objects={objects}", flush=True)
