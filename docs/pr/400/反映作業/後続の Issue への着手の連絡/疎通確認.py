"""後続の Issue・作業 PR・ラベルを gh で参照できるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402


def label_exists() -> None:
    """付けるラベルが後続のリポジトリにあるか。"""
    names = common.gh(
        "label",
        "list",
        "-R",
        common.REPO,
        "--search",
        common.LABEL,
        "--json",
        "name",
        "--jq",
        ".[].name",
    )
    if common.LABEL not in names.splitlines():
        msg = f"{common.REPO} にラベル {common.LABEL} が無い"
        raise RuntimeError(msg)


failed = False
for label, check in (
    (f"{common.REPO}#{common.ISSUE}", common.issue),
    (f"{common.SOURCE_REPO}#{common.SOURCE_PR}", common.merged_commit),
    (f"ラベル {common.LABEL}", label_exists),
    ("索引のサーバーの検索", lambda: common.shared.retry(common.shared.effect_violations)),
):
    try:
        check()
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(error)
sys.exit(1 if failed else 0)
