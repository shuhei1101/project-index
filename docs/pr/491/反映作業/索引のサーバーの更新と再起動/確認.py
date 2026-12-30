"""索引のサーバーがこの作業 PR の変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻り、書き込みでファイルの内容を使用できることを確認する。"""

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
# 変更の前のコードは、ファイルの指定を文字列でない値として拒否する。dry_run のため、文書は書き換わらない
try:
    expected = (Path(shared.CLONE) / shared.PROBE_FILE).read_text(encoding="utf-8")
    version = shared.retry(shared.probe_version)
    result = shared.retry(lambda: shared.write_from_file(version))
except Exception as error:  # noqa: BLE001
    print("ファイルを指定した書き込み: failed")
    print(f"POST {shared.DOCS_MCP} search_docs / write_docs: {error!r}")
    sys.exit(1)
if result.get("isError"):
    print("ファイルを指定した書き込み: failed")
    print(f"POST {shared.DOCS_MCP} write_docs")
    print("".join(item.get("text", "") for item in result["content"])[:500])
    sys.exit(1)
diff = result["structuredContent"]["results"][0]["diff"]
if f"+ description: {expected}" not in diff:
    print("ファイルを指定した書き込み: failed")
    print(f"差分にファイルの内容が無い: {diff[:500]}")
    sys.exit(1)
print(f"ファイルを指定した書き込み: ok（差分に「{expected}」を含む）")
