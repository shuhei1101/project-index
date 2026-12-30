"""配信元 project-index の行の write_api_kinds に、配信元の設定に無い種類が残っていないかを観測する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main() -> int:
    """観測した値を出し、どれかが合わなければ 1 を返却する。"""
    try:
        _, row = common.fetch()
    except RuntimeError as error:
        return common.fail("端末の設定の API", str(error))
    kinds = common.write_api_kinds(row)
    remaining = [kind for kind in common.KINDS if kind in kinds]
    result = "failed" if remaining else "ok"
    print(
        f"{common.TARGET} の writeApiKinds: {result}（残っている種類 {remaining}、今の値 {kinds}）"
    )
    # 配信を続けているか
    served = row.get("status")
    serving = served == "serving"
    print(f"{common.TARGET} の状態: {'ok' if serving else 'failed'}（{served}）")
    return 0 if not remaining and serving else 1


if __name__ == "__main__":
    sys.exit(main())
