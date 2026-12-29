"""npm で入れた mdmark の CLI を使用するように、手で配置した CLI を退避する。

npm の CLI が起動できることを確認してから退避し、最後に管理の MCP の update で入れ直しの成功を確認する。
"""

import json
import sys
import time

sys.dont_write_bytecode = True

import common  # noqa: E402

# npm install -g の上限。実測の最大 37 秒の 3 倍（全体の上限 240 秒に、update の入れ直しと合わせて収まる）
INSTALL_TIMEOUT_SEC = 110
MAX_ARGV = 2


def stop(step: str, detail: object) -> None:
    """失敗の結果の行と理由を出して終える。"""
    print(f"{step}: failed")
    print(detail)
    sys.exit(1)


# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    stop("前提確認", f"受け付けない引数: {sys.argv[1:]}")
dry_run = len(sys.argv) == MAX_ARGV
try:
    installed = common.installed_cli()
    ref = common.mdmark_ref()
    updated, running = common.shared.retry(common.server_is_updated)
except Exception as error:  # noqa: BLE001
    stop("前提確認", error)
if not updated:
    stop(
        "前提確認",
        f"索引のサーバーの稼働中の commit {running} は修正の前。先に「索引のサーバーの更新と再起動」を実行する",
    )
print("前提確認: ok")

# 計画（--dry-run もここを通る）
stamp = time.strftime("%Y%m%d-%H%M%S")
moves = [
    (path, path.with_name(f"{path.name}.bak-{stamp}"))
    for path in common.TARGETS
    if path.exists() or path.is_symlink()
]
install = ["npm", "install", "-g", f"{common.TAR_GZ}/{ref}"]
print(f"使用される CLI: {common.used_cli()}")
print(f"npm の配置先の CLI: {installed}")
print(f"実行するコマンド: {' '.join(install)}")
for path, backup in moves:
    print(f"退避: {path} -> {backup}")
if dry_run:
    print(f"npm の CLI の配置: {'changed' if moves else 'skipped'}")
    print(f"手で配置した CLI の退避: {'changed' if moves else 'skipped'}")
    print("update による入れ直し: changed")
    sys.exit(0)

# 適用 1: 退避する前に、npm の CLI を入れて起動を確認する
if moves:
    try:
        common.run(install, INSTALL_TIMEOUT_SEC)
        print(f"npm の CLI のバージョン: {common.version(installed)}")
    except Exception as error:  # noqa: BLE001
        stop("npm の CLI の配置", error)
    print("npm の CLI の配置: changed")
    # 適用 2: 同じフォルダの中での改名のため、中身を失わない
    for path, backup in moves:
        path.rename(backup)
        if not backup.exists():
            stop("手で配置した CLI の退避", f"{backup} がありません")
    print("手で配置した CLI の退避: changed")
else:
    print("npm の CLI の配置: skipped")
    print("手で配置した CLI の退避: skipped")

# 適用 3: update は冪等でないため再試行しない
try:
    result = common.shared.call_tool(
        common.shared.ADMIN_MCP, "update", {}, timeout=common.shared.TOTAL_SEC
    )
except Exception as error:  # noqa: BLE001
    stop("update による入れ直し", f"POST {common.shared.ADMIN_MCP} update: {error}")
outcome = result.get("structuredContent") or {}
print(json.dumps(outcome, ensure_ascii=False))
if result.get("isError") or not (outcome.get("mdmark") or {}).get("reinstalled"):
    stop("update による入れ直し", result.get("content"))
print("update による入れ直し: changed")
