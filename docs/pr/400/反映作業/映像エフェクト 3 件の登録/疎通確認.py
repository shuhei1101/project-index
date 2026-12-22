"""aituber の MCP・アセットの API・登録の引数のファイルと、更新した索引のサーバーに、読み取りだけでつながるかを確認する。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import common  # noqa: E402

failed = False


def report(label: str, problem: str | None) -> None:
    """対象ごとの結果の行を出す。"""
    global failed
    failed = failed or problem is not None
    print(f"{label}: {'ok' if problem is None else 'failed'}")
    if problem is not None:
        print(problem)


def check_mcp() -> str | None:
    """登録のツールがあり、読み取りのツールを呼べるか。"""
    with common.AituberMcp() as mcp:
        names = [
            tool["name"] for tool in mcp.request("tools/list", {}, common.READ_TIMEOUT_SEC)["tools"]
        ]
        read = mcp.request(
            "tools/call",
            {
                "name": "split_sentences",
                "arguments": {"lines": [{"character": {"id": "kotonoha-akane"}, "text": "確認。"}]},
            },
            common.READ_TIMEOUT_SEC,
        )
    if "register_asset" not in names:
        return f"{common.AITUBER_MCP} の tools/list に register_asset が無い"
    return str(read["content"]) if read.get("isError") else None


def check_api() -> str | None:
    """登録済みのアセットの詳細を取得できるか。"""
    return None if common.asset("motion-transform") else "motion-transform を取得できない"


def check_payloads() -> str | None:
    """引数の ID が固定値の 3 件と一致するか。"""
    ids = tuple(item["id"] for item in common.payloads())
    return None if ids == common.IDS else f"{common.PAYLOADS} の ID: {ids}"


def check_index() -> str | None:
    """索引のサーバーが、修正を取り込んだコードで動いているか。"""
    found = common.search_effects("kind", ["asset_visual_effect"])
    if common.violations(found):
        return "索引のサーバーが更新前。先に『索引のサーバーの更新と再起動』を実行する"
    return None


for name, check in (
    ("aituber の MCP", check_mcp),
    ("aituber のアセットの API", check_api),
    ("登録の引数のファイル", check_payloads),
    ("索引のサーバーの検査", check_index),
):
    try:
        report(name, check())
    except Exception as error:  # noqa: BLE001
        report(name, repr(error))
sys.exit(1 if failed else 0)
