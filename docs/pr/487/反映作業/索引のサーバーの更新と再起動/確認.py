"""索引のサーバーがこの作業 PR の変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻り、相対パスの worktree がエラーになることを確認する。"""

import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

try:
    head = shared.retry(shared.clone_head)
    merged = shared.has_change(head)
except Exception as error:  # noqa: BLE001
    print("クローンの HEAD: failed")
    print(f"git -C {shared.CLONE} rev-parse HEAD / show: {error}")
    sys.exit(1)
if not merged:
    print("クローンの HEAD: failed")
    print(f"{head} に {shared.CHANGED_FILE} の変更が無い（マージした変更を取り込んでいない）")
    sys.exit(1)
print(f"クローンの HEAD: ok（{head}）")
# 稼働中の commit・読み込みの終わり・配信元の状態は、共通のスクリプトが上限まで待って比べる
with tempfile.TemporaryDirectory() as directory:
    before = shared.BEFORE_FILE
    # 先にほかの作業が再起動していて、実行のスクリプトが skipped で終わった: 空の記録で commit と loading のみを確認する
    if not before.is_file():
        print("再起動の前との比較: skipped（記録が無い。先に再起動した作業の確認が比較する）")
        before = Path(directory) / "before.json"
        before.write_text("{}", encoding="utf-8")
    code = shared.restart_check.main(["verify", str(before), "--commit", head])
print(f"再起動の後の配信元の状態: {'ok' if code == 0 else 'failed'}")
if code != 0:
    sys.exit(code)
# 修正の前のコードは、相対パスを自身の作業場所のワークツリーに解決して正常に応答する
try:
    result = shared.retry(shared.search_with_relative_worktree)
except Exception as error:  # noqa: BLE001
    print("相対パスの worktree: failed")
    print(f"POST {shared.DOCS_MCP} search_docs: {error}")
    sys.exit(1)
text = "".join(item.get("text", "") for item in result["content"])
if not result.get("isError") or not text.startswith("WorktreeNotMatchedError"):
    print("相対パスの worktree: failed")
    print(f"POST {shared.DOCS_MCP} search_docs: {text[:500]}")
    sys.exit(1)
print(f"相対パスの worktree: ok（{text.splitlines()[0]}）")
