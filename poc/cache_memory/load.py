"""PoC: 決めた順の読み取りの要求を 12 クライアントで送信し、所要時間と応答のハッシュを記録する。

--scope full  … ワークツリー 40・配信元ごとに commit 30 の読み取りを、2 巡目以降は無作為の順で繰り返す
--scope small … 上限に達しない負荷（commit は配信元ごとに 1・ワークツリー 4）を繰り返す
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import time
from pathlib import Path

import httpx

from ruamel.yaml import YAML


def build(root: Path, scope: str) -> list[dict[str, object]]:
    sources = YAML(typ="safe").load((root / "settings.yaml").read_text())["sources"]
    repo_of = {s["id"]: s["config"][0].split("/repo/")[1].split("/")[0] for s in sources}
    ids = {repo: [i for i, r in repo_of.items() if r == repo] for repo in repo_of.values()}
    commits: dict[str, list[str]] = {}
    for line in (root / "commits.txt").read_text().splitlines():
        repo, sha = line.split()
        commits.setdefault(repo, []).append(sha)
    trees = [line.split(" ", 1) for line in (root / "worktrees.txt").read_text().splitlines()]
    full = scope == "full"
    jobs: list[dict[str, object]] = []
    for repo, path in trees if full else trees[::10]:
        jobs.append({"kind": "worktree", "source": ids[repo][0], "worktree": path})
    for repo, shas in commits.items():
        for sha in shas if full else shas[:1]:
            jobs.extend({"kind": "ref", "source": source, "ref": sha} for source in ids[repo])
    jobs.extend({"kind": "default", "source": source} for source in repo_of)
    return jobs


async def send(client: httpx.AsyncClient, base: str, job: dict[str, object]) -> httpx.Response:
    if job["kind"] == "ref":
        return await client.get(
            f"{base}/sources/{job['source']}/docs", params={"ref": job["ref"], "common_keys": "true"}
        )
    # 種類ごとの件数の集計（全文書を読み込む）
    arguments = {"source": job["source"], "outside_scope": True, "group_by": "kind", "format": "json"}
    if job["kind"] == "worktree":
        arguments = {"source": job["source"], "worktree": job["worktree"], "cwd": job["worktree"], "group_by": "kind", "format": "json"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_docs", "arguments": arguments}}
    return await client.post(f"{base}/mcp/", json=body, headers={"Accept": "application/json, text/event-stream"})


async def run(args: argparse.Namespace) -> None:
    base = f"http://127.0.0.1:{args.port}"
    rng = random.Random(399)
    jobs = build(Path(args.root), args.scope)
    out = open(args.out, "w", buffering=1, encoding="utf-8")  # noqa: SIM115
    queue: list[dict[str, object]] = []
    deadline = time.monotonic() + args.duration
    started = time.monotonic()
    rounds = 0

    def next_job() -> dict[str, object] | None:
        nonlocal rounds
        if not queue:
            if rounds and (time.monotonic() >= deadline or (args.rounds and rounds >= args.rounds)):
                return None
            queue.extend(rng.sample(jobs, len(jobs)))
            rounds += 1
        if time.monotonic() >= deadline:
            return None
        return queue.pop()

    async def client(index: int) -> None:
        async with httpx.AsyncClient(timeout=args.timeout) as http:
            while (job := next_job()) is not None:
                row = {**job, "round": rounds, "t": round(time.monotonic() - started, 2)}
                begin = time.perf_counter()
                try:
                    response = await send(http, base, job)
                    text = response.text
                    row["status"] = response.status_code
                    row["error"] = '"isError":true' in text
                    row["loading"] = "WorktreeLoadingError" in text
                    row["hash"] = hashlib.sha256(text.encode()).hexdigest()[:16]
                    if row["error"] or response.status_code >= 400:
                        row["detail"] = text[:300]
                except httpx.TimeoutException:
                    row["status"] = "timeout"
                except httpx.HTTPError as error:
                    row["status"] = repr(error)[:100]
                row["sec"] = round(time.perf_counter() - begin, 4)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")

    async def guard() -> None:
        """RSS の上限か端末の空きの下限で負荷を止め、サーバーは内訳の計測のために残す。"""
        nonlocal deadline
        async with httpx.AsyncClient(timeout=60) as http:
            while time.monotonic() < deadline:
                rss = (await http.get(f"http://127.0.0.1:{args.port + 1}/rss")).json()["rss_mb"]
                available = int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]) / 1024
                if rss > args.max_rss or available < args.min_available:
                    print(f"stopped rss={rss} available={available:.0f}", flush=True)
                    deadline = 0.0
                await asyncio.sleep(2)

    guarding = asyncio.create_task(guard())
    await asyncio.gather(*(client(i) for i in range(args.clients)))
    guarding.cancel()
    print(f"jobs={len(jobs)} rounds={rounds} sec={time.monotonic() - started:.0f}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="/tmp/pi-poc399")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--scope", choices=["full", "small"], default="full")
    parser.add_argument("--duration", type=float, default=1800)
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--max-rss", type=float, default=6000)
    parser.add_argument("--min-available", type=float, default=5000)
    parser.add_argument("--clients", type=int, default=12)
    parser.add_argument("--timeout", type=float, default=300)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
