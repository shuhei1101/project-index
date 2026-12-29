"""管理の MCP・保存先のファイル・会話の記録を、読み取りだけで参照できるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402


def _transcripts() -> object:
    """起動の後の会話の記録が 1 件以上あるかを確認する。"""
    found = common.transcripts(common.started_at())
    if not found:
        msg = f"{common.HOME}/{common.TRANSCRIPTS} に起動の後の記録が無い"
        raise RuntimeError(msg)
    return found


failed = False
for label, check in (
    ("管理の MCP の status", common.running_commit),
    ("保存先の作成時刻", common.started_at),
    ("会話の記録", _transcripts),
):
    try:
        common.shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(error)
sys.exit(1 if failed else 0)
