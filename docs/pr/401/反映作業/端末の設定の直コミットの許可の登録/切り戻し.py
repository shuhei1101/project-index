"""配信元 project-index の行の write_api_kinds から rule_index を除き、再読み込みさせる。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main() -> int:
    """1 行の変更で rule_index を除いた write_api_kinds を送信する。"""
    status, body = common.request("GET", "/settings/sources")
    row = common.api_row(body) if status == common.HTTP_OK else None
    if row is None:
        print("直コミットできる種類の戻し: failed")
        print(
            f"GET /settings/sources: {status}（{common.TARGET} の行が無いか応答が 200 でない）",
            file=sys.stderr,
        )
        return 1
    current = common.write_api_kinds(row)
    if common.KIND not in current:
        print("直コミットできる種類の戻し: skipped")
        return 0
    kinds = [kind for kind in current if kind != common.KIND]
    status, result = common.request(
        "PATCH",
        f"/settings/sources/{common.TARGET}",
        {
            "expectedVersion": body["version"],
            "source": {"direct_commit": {"write_api_kinds": kinds}},
        },
    )
    if status != common.HTTP_OK:
        print("直コミットできる種類の戻し: failed")
        print(f"PATCH /settings/sources/{common.TARGET}: {status} {result}", file=sys.stderr)
        return 1
    print("直コミットできる種類の戻し: changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
