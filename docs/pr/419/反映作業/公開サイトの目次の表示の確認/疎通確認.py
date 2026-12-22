"""GitHub の API と公開サイトに、読み取りだけでつながるかを確認する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

failed = False
for label, check in (
    ("リモートの develop", common.develop_head),
    ("公開サイトのビルド", common.latest_build),
    ("公開サイト", lambda: common.page("guide")),
):
    try:
        common.shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(f"{common.REPO} / {common.SITE}: {error}")
sys.exit(1 if failed else 0)
