"""配信元 project-index の行の write_api_kinds に module・docs_folder を加え、再読み込みさせる。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402


def main() -> int:
    """1 行の変更で、削除した種類を加えた write_api_kinds を送信する。"""
    step = "削除した種類の書き戻し"
    try:
        version, row = common.fetch()
        current = common.write_api_kinds(row)
        if common.with_kinds(current) == current:
            print(f"{step}: skipped")
            return 0
        common.apply_kinds(version, row, common.with_kinds)
    except RuntimeError as error:
        return common.fail(step, str(error))
    print(f"{step}: changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
