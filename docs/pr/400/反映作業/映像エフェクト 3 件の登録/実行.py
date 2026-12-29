"""登録を拒否された映像エフェクト 3 件を、aituber の MCP の register_asset で登録する。"""

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

# 受け付ける引数は、無し（本番）か --dry-run のみ
MAX_ARGV = 2

# 前提確認
if len(sys.argv) > MAX_ARGV or (len(sys.argv) == MAX_ARGV and sys.argv[1] != "--dry-run"):
    print("前提確認: failed")
    print(f"受け付けない引数: {sys.argv[1:]}")
    sys.exit(1)
dry_run = len(sys.argv) == MAX_ARGV
try:
    items = common.payloads()
    ids = tuple(item["id"] for item in items)
    if ids != common.IDS:
        msg = f"{common.PAYLOADS} の ID が一致しない: {ids}"
        raise RuntimeError(msg)
    _, outdated = common.shared.retry(common.shared.effect_violations) or (0, [])
    pending = [item for item in items if common.asset(item["id"]) is None]
    with common.AituberMcp() as mcp:
        tools = mcp.tools()
    schema = tools["register_asset"]["inputSchema"]
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(
        f"{common.PAYLOADS} / {common.shared.DOCS_MCP} / {common.ASSETS_API} / {common.AITUBER_MCP}: {error!r}"
    )
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
for item in items:
    missing = [key for key in schema["required"] if key not in item]
    unknown = [key for key in item if key not in schema["properties"]]
    if missing or unknown:
        print(f"{item['id']} の引数: failed")
        print(f"register_asset の引数と合わない（無い: {missing}・知らない: {unknown}）")
        sys.exit(1)
    print(f"{item['id']} の引数: ok")
if outdated:
    # 更新前の索引のサーバーでは登録が拒否される
    print(f"索引のサーバーの更新: missing（エフェクトの違反 {len(outdated)} 件）")
    if not dry_run:
        print("前提確認: failed")
        print("先に『索引のサーバーの更新と再起動』を実行する")
        sys.exit(1)
else:
    print("索引のサーバーの更新: ok")
pending_ids = [item["id"] for item in pending]
for asset_id in ids:
    if asset_id not in pending_ids:
        print(f"{asset_id} の登録: skipped（登録済み）")
    elif dry_run:
        print(f"{asset_id} の登録: changed")
if dry_run or not pending:
    sys.exit(0)

# 適用: 登録は冪等でないため再試行しない。止まった後の再実行は、未登録のもののみを登録する
with common.AituberMcp() as mcp:
    for item in pending:
        # 登録の途中で打ち切らないよう、残り時間が 1 件の上限に満たない場合は始めない
        if common.shared.remaining() < common.WRITE_TIMEOUT_SEC:
            print(f"{item['id']} の登録: failed")
            print("全体の待ちの残り時間が足りない。再実行すると、未登録のもののみを登録する")
            sys.exit(1)
        try:
            result = mcp.request(
                "tools/call",
                {"name": "register_asset", "arguments": item},
                common.WRITE_TIMEOUT_SEC,
            )
        except Exception as error:  # noqa: BLE001
            print(f"{item['id']} の登録: failed")
            print(f"POST {common.AITUBER_MCP} register_asset: {error!r}")
            sys.exit(1)
        if result.get("isError"):
            print(f"{item['id']} の登録: failed")
            print(f"POST {common.AITUBER_MCP} register_asset")
            print(result.get("content"))
            sys.exit(1)
        print(f"{item['id']} の登録: changed")
