"""配信元の設定のファイルと端末の設定の API に、読み取りだけでつながるかを確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main() -> int:
    """対象ごとに 1 行の結果を出し、`failed` があれば 1 を返却する。"""
    failed = 0
    # 配信元の設定のファイル
    if common.CONFIG.is_file():
        print("配信元の設定のファイル: ok")
    else:
        failed |= common.fail("配信元の設定のファイル", f"{common.CONFIG} がありません")
    # 端末の設定の API と対象の行
    try:
        common.fetch()
        print("端末の設定の API: ok")
    except RuntimeError as error:
        failed |= common.fail("端末の設定の API", str(error))
    return failed


if __name__ == "__main__":
    sys.exit(main())
