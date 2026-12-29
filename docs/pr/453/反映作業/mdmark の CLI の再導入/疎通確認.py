"""管理の MCP・稼働中のサーバーが追従している mdmark のバージョン・端末の CLI を、読み取りのみで確認する。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cli  # noqa: E402
import shared  # noqa: E402

failed = False
# 稼働中のサーバーが、マージした既定値を含むコードで動いているか
try:
    running = str(shared.retry(shared.status)["commit"])
    print("管理の MCP の status: ok")
    tracked = shared.tracked_version(running)
    if tracked == shared.EXPECTED_VERSION:
        print("稼働中のサーバーのコード: ok")
    else:
        failed = True
        print("稼働中のサーバーのコード: failed")
        print(
            f"起動した commit {running} の既定の参照が {tracked}。先に「索引のサーバーの更新と再起動」を実行する"
        )
except Exception as error:  # noqa: BLE001
    failed = True
    print("管理の MCP の status: failed")
    print(f"{shared.ADMIN_MCP} / {shared.CLONE}: {error}")
# 端末の CLI
try:
    print(f"mdmark の CLI: ok（{cli.version()}）")
except Exception as error:  # noqa: BLE001
    failed = True
    print("mdmark の CLI: failed")
    print(error)
sys.exit(1 if failed else 0)
