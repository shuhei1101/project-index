"""登録した映像エフェクト 3 件を、aituber のアセットの削除の API で削除する。"""

import sys
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True

import common  # noqa: E402


def delete(asset_id: str, version: str) -> None:
    """アセットを 1 回削除する。"""
    url = f"{common.ASSETS_API}/{asset_id}?version={urllib.parse.quote(version, safe='')}"
    request = urllib.request.Request(url, method="DELETE")  # noqa: S310
    timeout = common.shared.within(common.WRITE_TIMEOUT_SEC)
    urllib.request.urlopen(request, timeout=timeout).close()  # noqa: S310


for target in common.IDS:
    try:
        detail = common.asset(target)
        if detail is None:
            print(f"{target} の削除: skipped（登録されていない）")
            continue
        version = str(detail["version"])
        # 再試行の前に、削除済みかを再判定する
        common.shared.retry(
            lambda target=target, version=version: delete(target, version),
            applied=lambda target=target: common.asset(target) is None,
        )
    except Exception as error:  # noqa: BLE001
        print(f"{target} の削除: failed")
        body = error.read().decode()[:500] if isinstance(error, urllib.error.HTTPError) else ""
        print(f"DELETE {common.ASSETS_API}/{target}: {error} {body}")
        sys.exit(1)
    print(f"{target} の削除: changed")
