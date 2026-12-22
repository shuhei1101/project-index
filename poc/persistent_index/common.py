"""計測で共有する、複製した配信元を読むサーバーの部品の組み立て。"""
import os, sys, time, resource
from pathlib import Path
OUT = Path("/tmp/poc-413")
sys.setrecursionlimit(5000)

def handlers(state, *, only=None, fresh=False):
    import json, shutil
    from project_index.shared.yaml_io import load_yaml
    state = OUT / "state" / state
    if fresh and state.exists():
        shutil.rmtree(state)
    state.mkdir(parents=True, exist_ok=True)
    config = load_yaml((OUT / "settings.yaml").read_text())
    config["state_dir"] = str(state)
    if only:
        config["sources"] = [s for s in config["sources"] if s["id"] in only]
    file = state / "settings.yaml"
    file.write_text(json.dumps(config, ensure_ascii=False))
    os.environ.update(PROJECT_INDEX_CONFIG=str(file), PROJECT_INDEX_STATE_DIR=str(state), UV_NO_SYNC="1", PYTHONDONTWRITEBYTECODE="1")
    from project_index.main import build_handlers
    from project_index.features.settings.query import load_terminal_config
    from project_index.shared.settings import load_settings
    settings = load_settings()
    terminal = load_terminal_config(settings.config_file, settings=settings)
    h = build_handlers(terminal, settings)
    h.registry.load(terminal)
    return h

def rss_mb():
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS"):
            return int(line.split()[1]) / 1024

def worktrees(name):
    return sorted(p for p in (OUT / "repo" / name / ".claude/worktrees").iterdir() if (p / ".git").exists())

class timed:
    def __init__(self, name): self.name = name
    def __enter__(self): self.t = time.perf_counter(); self.c = time.process_time(); return self
    def __exit__(self, *a):
        self.wall = time.perf_counter() - self.t; self.cpu = time.process_time() - self.c
        print(f"{self.name}: {self.wall:.3f}s cpu={self.cpu:.3f}s rss={rss_mb():.0f}MB load={os.getloadavg()[0]:.0f}", flush=True)
