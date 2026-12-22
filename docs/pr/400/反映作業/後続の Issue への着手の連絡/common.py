"""後続の Issue の状態を読む共通の処理と、連絡の本文。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared

REPO = "shuhei1101/aituber"
ISSUE = "576"
LABEL = "確認:task-planner"
SOURCE_REPO = "shuhei1101/project-index"
SOURCE_PR = "400"
MARKER = "<!-- project-index#400 -->"
# gh の 1 回の上限。実測の最大 0.58 秒の 10 倍（4 種類を 3 回ずつ計測）を切り上げる
GH_TIMEOUT_SEC = 10
# 回復の時刻を取得できない二次のレートリミットの待ち（GitHub の公開仕様の、1 分以上待つ指定）
SECONDARY_LIMIT_SEC = 60
RATE_LIMIT = re.compile(r"rate limit|HTTP 429", re.IGNORECASE)
TRANSIENT = re.compile(
    r"HTTP 5\d\d|timeout|timed out|connection|error connecting|TLS|EOF|no such host", re.IGNORECASE
)


def gh_once(*args: str, text: str | None = None) -> str:
    """gh を 1 回実行し、標準出力を返却する（失敗は再試行できるかで分ける）。"""
    result = subprocess.run(
        ["gh", *args],
        input=text,
        capture_output=True,
        text=True,
        timeout=shared.within(GH_TIMEOUT_SEC),
        check=False,
    )
    if result.returncode == 0:
        return result.stdout
    message = f"gh {' '.join(args)}: {result.stderr.strip()}"
    if RATE_LIMIT.search(result.stderr):
        raise shared.RateLimitError(message, _reset_at())
    if TRANSIENT.search(result.stderr):
        raise shared.TransientError(message)
    raise RuntimeError(message)


def _reset_at() -> float:
    """使い切ったレートリミットの回復の時刻を返却する（残りがある場合は、二次のレートリミットとして扱う）。"""
    result = subprocess.run(
        ["gh", "api", "rate_limit"],
        capture_output=True,
        text=True,
        timeout=shared.within(GH_TIMEOUT_SEC),
        check=False,
    )
    limits = json.loads(result.stdout)["resources"] if result.returncode == 0 else {}
    resets = [
        limits[name]["reset"]
        for name in ("core", "graphql")
        if name in limits and limits[name]["remaining"] == 0
    ]
    return max(resets) if resets else time.time() + SECONDARY_LIMIT_SEC


def gh(*args: str) -> str:
    """読み取りの gh を、一時的な失敗を再試行して実行する。"""
    return shared.retry(lambda: gh_once(*args)) or ""


def issue() -> dict[str, object]:
    """後続の Issue の状態・連絡済みか・連絡の後にラベルを付けたかを取得する。"""
    found = json.loads(gh("issue", "view", ISSUE, "-R", REPO, "--json", "state,labels,comments"))
    noticed_at = [c["createdAt"] for c in found["comments"] if MARKER in c["body"]]
    events = json.loads(gh("api", "--paginate", "--slurp", f"repos/{REPO}/issues/{ISSUE}/events"))
    labeled_at = [
        event["created_at"]
        for page in events
        for event in page
        if event["event"] == "labeled" and event["label"]["name"] == LABEL
    ]
    return {
        "state": found["state"],
        "noticed": bool(noticed_at),
        # ラベルが付いているか、連絡の後に付けた（受け取った側が処理を終えて外した場合を含む）
        "labeled": LABEL in [label["name"] for label in found["labels"]]
        or any(at >= noticed_at[0] for at in labeled_at if noticed_at),
    }


def merged_commit() -> str | None:
    """作業 PR をマージした commit を取得する（マージ前は `None`）。"""
    found = json.loads(
        gh("pr", "view", SOURCE_PR, "-R", SOURCE_REPO, "--json", "state,mergeCommit")
    )
    return found["mergeCommit"]["oid"] if found["state"] == "MERGED" else None


def body(commit: str) -> str:
    """連絡の本文を作る。"""
    return f"""> from: planner
> to: task-planner

この Issue の依存だった project-index の修正が完了し、着手できる。

- 修正: [shuhei1101/project-index#{SOURCE_PR}](https://github.com/{SOURCE_REPO}/pull/{SOURCE_PR})（commit [{commit if commit.startswith("{") else commit[:8]}](https://github.com/{SOURCE_REPO}/commit/{commit})）
- 起点: [shuhei1101/project-index#398](https://github.com/{SOURCE_REPO}/issues/398)
- 内容: スキーマの `$ref` と同じ階層のキーと参照先の両方で検査する。稼働中の索引のサーバーへ反映済みで、`asset_visual_effect`・`asset_audio_effect` の検索結果に `additionalProperties` の違反の行が付かない

{MARKER}
"""
