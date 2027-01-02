"""索引のサーバーがこの作業 PR の変更を含む commit で起動し、再起動の前に配信していた配信元が全て配信に戻り、書き込みで引用符を付けることを確認する。"""

import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402


def check_clone() -> str | None:
    """クローンの HEAD がこの作業 PR の変更を含むかを確認し、含む場合のみ commit を返却する。"""
    try:
        head = shared.retry(shared.clone_head)
        merged = shared.has_change(head)
    except Exception as error:  # noqa: BLE001
        print(f"クローンの HEAD: failed（{error!r}）", flush=True)
        return None
    if not merged:
        print(f"クローンの HEAD: failed（{head} に変更が無い）", flush=True)
        return None
    print(f"クローンの HEAD: ok（{head}）", flush=True)
    return head


def check_quote() -> bool:
    """`dry_run` の書き込みの差分で、YAML 1.1 で数になる文字列に引用符が付くかを確認する。"""
    label = "引用符を付ける書き込み"
    try:
        version = shared.retry(shared.probe_version)
        result = shared.retry(lambda: shared.probe_write(version))
        if result.get("isError"):
            text = "".join(item.get("text", "") for item in result["content"])
            print(f"{label}: failed（write_docs のエラー: {text[:500]}）", flush=True)
            return False
        diff = result["structuredContent"]["results"][0]["diff"]
    except Exception as error:  # noqa: BLE001
        print(f"{label}: failed（{error!r}）", flush=True)
        return False
    ok = f"+ description: '{shared.PROBE_TEXT}'" in diff
    added = [line for line in diff.splitlines() if line.startswith("+")]
    print(f"{label}: {'ok' if ok else 'failed'}（{' / '.join(added)[:200]}）", flush=True)
    return ok


def check_sources(head: str) -> bool:
    """稼働中の commit・読み込みの終わり・配信元の状態を、共通のスクリプトで上限まで待って比べる。"""
    with tempfile.TemporaryDirectory() as directory:
        before = shared.BEFORE_FILE
        # 先にほかの作業が再起動し、実行が skipped で終わった: 空の記録で commit と loading のみを確認する
        if not before.is_file():
            print("再起動の前との比較: skipped（記録が無い）", flush=True)
            before = Path(directory) / "before.json"
            before.write_text("{}", encoding="utf-8")
        code = shared.restart_check.main(["verify", str(before), "--commit", head])
    print(f"再起動の後の配信元の状態: {'ok' if code == 0 else 'failed'}", flush=True)
    return code == 0


clone = check_clone()
# 待ちを含む判定は後に並べるが、再起動の直後は応答できないため、配信元の状態を先に確認する
if clone is None:
    print("再起動の後の配信元の状態: missing（未実行: クローンに変更が無いため）", flush=True)
    sources_ok = False
else:
    sources_ok = check_sources(clone)
# 稼働中のコードに依存しない読み取りのため、前の判定が failed でも実行する
quote_ok = check_quote()
sys.exit(0 if clone is not None and sources_ok and quote_ok else 1)
