"""後続の Issue の状態を読む共通の処理と、連絡の本文。"""

from __future__ import annotations

import json
import subprocess

REPO = "shuhei1101/aituber"
ISSUE = "576"
LABEL = "確認:task-planner"
SOURCE_REPO = "shuhei1101/project-index"
SOURCE_PR = "400"
MARKER = "<!-- project-index#400 -->"
GH_TIMEOUT_SEC = 60


def gh(*args: str, text: str | None = None) -> str:
    """gh を 1 回実行し、標準出力を返却する。"""
    result = subprocess.run(
        ["gh", *args],
        input=text,
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT_SEC,
        check=False,
    )
    if result.returncode != 0:
        msg = f"gh {' '.join(args)}: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return result.stdout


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
