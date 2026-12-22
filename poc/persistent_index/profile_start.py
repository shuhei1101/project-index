"""起動時の配信元の読み込みの内訳を計測する。"""
import sys, cProfile, pstats
from common import *
os.environ["POC_STORE"] = str(OUT / "state/serve-B/parse.sqlite3")
from project_index.features.sources import script_check, assemble
prof = cProfile.Profile(); prof.enable()
with timed("配信元の読み込み"): h = handlers("start", only=sys.argv[1].split(","), fresh=True)
prof.disable(); pstats.Stats(prof).sort_stats("cumulative").print_stats(45)
