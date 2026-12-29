"""npm・mdmark の配布元・索引のサーバーに、読み取りだけでつながるかを確認する。"""

import sys
import urllib.request

sys.dont_write_bytecode = True

import common  # noqa: E402


def tar_gz() -> None:
    """配布元へ HEAD の要求を送信する。"""
    url = f"{common.TAR_GZ}/{common.mdmark_ref()}"
    request = urllib.request.Request(url, method="HEAD")  # noqa: S310
    with urllib.request.urlopen(request, timeout=common.shared.READ_TIMEOUT_SEC):  # noqa: S310
        pass


def server() -> None:
    """索引のサーバーが修正の後のコードで動いているかを確認する。"""
    updated, running = common.server_is_updated()
    if not updated:
        msg = (
            f"稼働中の commit {running} は修正の前。先に「索引のサーバーの更新と再起動」を実行する"
        )
        raise RuntimeError(msg)


failed = False
for label, check in (
    ("npm の配置先", common.installed_cli),
    ("mdmark の配布元", tar_gz),
    ("索引のサーバー", server),
):
    try:
        common.shared.retry(check)
        print(f"{label}: ok")
    except Exception as error:  # noqa: BLE001
        failed = True
        print(f"{label}: failed")
        print(error)
sys.exit(1 if failed else 0)
