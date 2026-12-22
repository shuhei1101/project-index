"""複製した配信元で `project-index serve` を起動し、MCP のツールを HTTP で呼ぶ。"""
import json, os, signal, socket, subprocess, sys, threading, time, urllib.request, shutil
from pathlib import Path
OUT = Path("/tmp/poc-413"); ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

class Server:
    """構成 A（保存しない）・B（保存する）のサーバー 1 つ。"""
    def __init__(self, mode, port, *, fresh=False, extra=None):
        from project_index.shared.yaml_io import load_yaml
        self.mode, self.port = mode, port
        self.state = OUT / "state" / f"serve-{mode}"
        if fresh: shutil.rmtree(self.state, ignore_errors=True)
        self.state.mkdir(parents=True, exist_ok=True)
        config = load_yaml((OUT / "settings.yaml").read_text()); config["state_dir"] = str(self.state); config["port"] = port
        (self.state / "settings.yaml").write_text(json.dumps(config, ensure_ascii=False))
        env = {**os.environ, "PROJECT_INDEX_CONFIG": str(self.state / "settings.yaml"), "PROJECT_INDEX_PORT": str(port), "PROJECT_INDEX_STATE_DIR": str(self.state),
               "UV_NO_SYNC": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT / "src")}
        env.pop("POC_STORE", None)
        if mode != "A": env["POC_STORE"] = str(self.state / "parse.sqlite3")
        self.log = open(self.state / "out.log", "ab"); self.started = time.monotonic()
        self.process = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-B", "-m", "project_index", "serve"], env=env, stdout=self.log, stderr=self.log, start_new_session=True)
    def wait(self, sec=60):
        while time.monotonic() - self.started < sec:
            try: socket.create_connection(("127.0.0.1", self.port), 1).close(); break
            except OSError: time.sleep(0.1)
        return time.monotonic() - self.started
    def call(self, name, timeout=60, path="/mcp/", **arguments):
        """(所要時間, 結果の種類, 本文) を返す。上限は Claude Code の要求の待ち時間と同じ 60 秒。"""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", body, {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        t = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response: raw = response.read().decode()
        except TimeoutError: return time.monotonic() - t, "timeout", ""
        except Exception as e: return time.monotonic() - t, "timeout" if "timed out" in str(e) else "http", str(e)
        if raw.startswith(("event:", "data:")) or "\ndata:" in raw: raw = next(l[5:] for l in raw.splitlines() if l.startswith("data:"))
        reply = json.loads(raw); result = reply.get("result")
        if result is None: return time.monotonic() - t, "rpc", str(reply.get("error"))[:300]
        text = "".join(p.get("text", "") for p in result["content"])
        kind = "ok" if not result.get("isError") else "loading" if "読み込み中" in text else "error"
        return time.monotonic() - t, kind, text
    def tree(self):
        """サーバーと子プロセスの RSS の合計（MB）。"""
        pids, total = [self.process.pid], 0.0
        while pids:
            pid = pids.pop()
            try:
                total += next(int(l.split()[1]) for l in open(f"/proc/{pid}/status") if l.startswith("VmRSS")) / 1024
                pids += [int(c) for t in os.listdir(f"/proc/{pid}/task") for c in open(f"/proc/{pid}/task/{t}/children").read().split()]
            except (OSError, StopIteration): pass
        return total
    def stop(self):
        self.process.send_signal(signal.SIGTERM)
        try: self.process.wait(30)
        except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()

def pct(values, p):
    v = sorted(values); return v[min(len(v) - 1, int(len(v) * p))] if v else float("nan")
