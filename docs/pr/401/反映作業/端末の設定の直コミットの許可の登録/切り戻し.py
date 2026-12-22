"""配信元 project-index の行の write_api_kinds から rule_index を除き、再読み込みさせる。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main() -> int:
    """1 行の変更で rule_index を除いた write_api_kinds を送信する。"""
    step = "直コミットできる種類の戻し"
    try:
        version, row = common.fetch()
        if common.KIND not in common.write_api_kinds(row):
            print(f"{step}: skipped")
            return 0
        common.apply_kinds(version, row, common.without_kind)
    except RuntimeError as error:
        return common.fail(step, str(error))
    print(f"{step}: changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
