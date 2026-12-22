"""登録した映像エフェクト 3 件を、aituber のアセットの削除の API で削除する。"""

import sys
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True

import common  # noqa: E402

# 3 件の合計を、起動する側の待ちの上限 300 秒に収める
DELETE_TIMEOUT_SEC = 80

for asset_id in common.IDS:
    detail = common.asset(asset_id)
    if detail is None:
        print(f"{asset_id} の削除: skipped（登録されていない）")
        continue
    version = urllib.parse.quote(str(detail["version"]), safe="")
    url = f"{common.ASSETS_API}/{asset_id}?version={version}"
    try:
        request = urllib.request.Request(url, method="DELETE")  # noqa: S310
        urllib.request.urlopen(request, timeout=DELETE_TIMEOUT_SEC).close()  # noqa: S310
    except urllib.error.HTTPError as error:
        print(f"{asset_id} の削除: failed")
        print(f"DELETE {url}: {error.code} {error.read().decode()[:500]}")
        sys.exit(1)
    except OSError as error:
        print(f"{asset_id} の削除: failed")
        print(f"DELETE {url}: {error}")
        sys.exit(1)
    print(f"{asset_id} の削除: changed")
