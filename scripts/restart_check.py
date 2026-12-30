"""索引のサーバーの再起動の前に配信元の設定を検査して状態を記録し、再起動の後に悪化した配信元を失敗にする。

# 再起動の前に、配信元の設定を検査し、配信中の配信元と除外した行の種類を記録する
# （再起動の後のコードを持つチェックアウトの直下で実行する）
uv run python scripts/restart_check.py record /tmp/before.json
# 再起動の後に、記録した状態から悪化していないことを確認する（上限まで待つ）
python3 scripts/restart_check.py verify /tmp/before.json --commit {再起動の後の commit}
"""

import argparse
import json
import os
import re
import sys
import time
import traceback
import urllib.request
from collections.abc import Mapping
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from http.client import HTTPResponse

# 確認する索引のサーバーの管理の MCP
ADMIN_MCP = f"http://127.0.0.1:{os.environ.get('PROJECT_INDEX_PORT', '8786')}/_admin/mcp/"
# `status` の 1 回の応答を待つ秒数の上限（負荷平均 50 の端末の実測が 25 秒を超えたため、その約 2 倍）
STATUS_TIMEOUT_SEC = 60
# `verify` が合格を待つ秒数の上限。全ての配信元の読み込みの実測の最大 60 秒と、3 回目までの再試行の間隔 70 秒の合計に、
# 余裕 50% を加えて切り上げた値。起動する側の待ちの上限は、最後の `status` の 60 秒を加えた値より長い 300 秒にする
WAIT_SEC = 200
# `verify` が状態を取得する間隔の秒数（配信元の読み込みの再試行の、最初の間隔 10 秒より短くする）
INTERVAL_SEC = 5
# 状態を取得できない 1 回分の失敗（接続の失敗・時間切れ・応答の誤り）
FETCH_ERRORS = (OSError, HTTPException, ValueError, KeyError)


def fetch_status() -> dict[str, object]:
    """管理の MCP の `status` を 1 回呼び、応答を返却する。"""
    params = {"name": "status", "arguments": {"format": "json"}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    request = urllib.request.Request(
        ADMIN_MCP,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with cast(
        "HTTPResponse",
        urllib.request.urlopen(request, timeout=STATUS_TIMEOUT_SEC),  # noqa: S310
    ) as response:
        raw = response.read().decode()
    # 応答がイベントの形式なら、`data:` の行が本文
    event = re.search(r"^data: (.*)$", raw, re.MULTILINE)
    message = cast("dict[str, dict[str, object]]", json.loads(event.group(1) if event else raw))
    return cast("dict[str, object]", message["result"]["structuredContent"])


def planned_status() -> dict[str, object]:
    """起動と同じ処理で端末の設定の配信元を読み込み、`status` の応答と同じキーの状態を返却する。"""
    # `verify` と、このファイルを import するスクリプトを標準ライブラリのみで動かすため、ここで import する
    from project_index.features.search.exclusion import search_exclude_violations
    from project_index.features.settings.query import load_terminal_config
    from project_index.features.sources.registry import SourceRegistry
    from project_index.shared.settings import load_settings
    from project_index.shared.timeouts import configure_timeouts

    # 端末の設定と、git などの待ち時間の上限を、起動と同じ値にする
    settings = load_settings()
    terminal = load_terminal_config(settings.config_file, settings=settings)
    configure_timeouts(terminal.timeouts)
    # 全ての行を読み込む（一時的に失敗した行の再試行は待たない）
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.load(terminal)
    return {
        "sources": [
            {
                "id": source.id,
                "status": source.status,
                "errors": [f"{error.path}: {error.rule}" for error in source.errors],
                "excluded_rows": [
                    {"kind": row.kind, "errors": list(row.errors)} for row in source.excluded_rows
                ],
            }
            for source in registry.statuses()
        ]
    }


def _rows(value: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    """応答の配列のキーの値を返却する（空の配列はキーが無い）。"""
    return cast("list[Mapping[str, object]]", value.get(key, []))


def _reasons(value: Mapping[str, object]) -> str:
    """配信元か除外した行の理由を 1 つの文字列にする。"""
    return "、".join(cast("list[str]", value.get("errors", [])))


def baseline(status: Mapping[str, object]) -> dict[str, list[str]]:
    """状態の応答から、配信中の配信元と除外した行の種類を取り出す。"""
    return {
        str(source["id"]): [str(row["kind"]) for row in _rows(source, "excluded_rows")]
        for source in _rows(status, "sources")
        if source["status"] == "serving"
    }


def regressions(before: Mapping[str, list[str]], status: Mapping[str, object]) -> list[str]:
    """再起動の前に配信していた配信元の停止と、除外した行の増加を並べる。"""
    current = {str(source["id"]): source for source in _rows(status, "sources")}
    found: list[str] = []
    for source_id, kinds in before.items():
        source = current.get(source_id)
        if source is None:
            found.append(f"{source_id}: 端末の設定の一覧に無い")
        elif source["status"] != "serving":
            found.append(f"{source_id}: 配信していない（{source['status']}: {_reasons(source)}）")
        else:
            # 配信中: 再起動の前に無かった除外の行だけを並べる
            found += [
                f"{source_id}: 除外した行が増えた（{row['kind']}: {_reasons(row)}）"
                for row in _rows(source, "excluded_rows")
                if row["kind"] not in kinds
            ]
    return found


def _problems(before: Mapping[str, list[str]], commit: str) -> list[str]:
    """状態を 1 回取得し、合格しない理由を並べる（合格なら空）。"""
    try:
        status = fetch_status()
    except FETCH_ERRORS as error:
        return [f"状態を取得できない（{type(error).__name__}: {error}）"]
    # 再起動の前のプロセスか、起動の読み込みの途中: 配信元を比べない
    if status.get("commit") != commit:
        return [f"稼働中の commit が {status.get('commit')} で、{commit} ではない"]
    if status.get("loading"):
        return ["起動の読み込みが終わっていない"]
    return regressions(before, status)


def _record(file: Path) -> int:
    """配信元の設定を検査し、再起動の前の状態をファイルに記録する。"""
    try:
        status = fetch_status()
    except FETCH_ERRORS as error:
        print(f"状態を取得できない（{type(error).__name__}: {error}）")
        return 1
    if status.get("loading"):
        print("起動の読み込みが終わっていないため記録しない")
        return 1
    before = baseline(status)
    # 再起動すると配信が止まるか、除外の行が増える配信元がある: 記録せずに再起動を止めさせる
    if problems := regressions(before, planned_status()):
        print("再起動すると悪化する配信元があるため記録しない")
        print("\n".join(problems))
        return 1
    file.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"記録した: {file}")
    return 0


def _verify(file: Path, commit: str) -> int:
    """再起動の後の状態が記録より悪化していないことを、上限まで待って確認する。"""
    before = cast("dict[str, list[str]]", json.loads(file.read_text(encoding="utf-8")))
    limit = time.monotonic() + WAIT_SEC
    # 一時的に失敗した配信元は自動の再試行で戻るため、上限まで待ってから失敗にする
    while problems := _problems(before, commit):
        if time.monotonic() + INTERVAL_SEC > limit:
            print("\n".join(problems))
            return 1
        time.sleep(INTERVAL_SEC)
    print(f"合格: {len(before)} 件の配信元が、再起動の前と同じ種類を配信している")
    return 0


def main(argv: list[str] | None = None) -> int:
    """`record` で配信元の設定を検査して再起動の前の状態を記録し、`verify` で再起動の後の状態と比べる。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record", help="配信元の設定を検査し、再起動の前の状態を記録する")
    record.add_argument("file", type=Path)
    verify = commands.add_parser("verify", help="再起動の後の状態を記録と比べる")
    verify.add_argument("file", type=Path)
    verify.add_argument("--commit", required=True, help="再起動の後に稼働しているはずの commit")
    args = parser.parse_args(argv)
    file = cast("Path", args.file)
    if cast("str", args.command) == "record":
        return _record(file)
    return _verify(file, cast("str", args.commit))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
