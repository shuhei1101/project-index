"""端末の設定の待ち時間の上限の値と、時間切れの表示の文面。"""

import logging
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

# 所要時間をログに残す、上限に対する割合
LONG_WAIT_RATIO = 0.5

type TimeoutName = Literal[
    "script_sec",
    "docs_mcp_write_deadline_sec",
    "source_load_sec",
    "docs_mcp_response_sec",
    "write_api_response_sec",
    "write_api_write_deadline_sec",
    "git_sec",
    "git_archive_sec",
    "update_command_sec",
    "update_check_sec",
    "process_stop_sec",
    "parse_store_load_sec",
    "parse_store_upkeep_sec",
    "hook_connect_sec",
    "hook_request_sec",
    "admin_mcp_source_load_sec",
]


class Timeouts(BaseModel):
    """端末の設定の `timeouts` の値（どれも秒）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # 検査・変換・生成のスクリプト 1 回
    script_sec: int = Field(default=30, ge=1)
    # 文書の MCP で、要求を受けてからファイルを書き換え始めてよい上限
    docs_mcp_write_deadline_sec: int = Field(default=60, ge=1)
    # 管理の MCP 以外の要求が、配信元とワークツリーの読み込みを待つ合計
    source_load_sec: int = Field(default=50, ge=1)
    # 文書の MCP が、要求を受けてから応答を返却するまで
    docs_mcp_response_sec: int = Field(default=90, ge=17, le=96)
    # 書き込みの API が、要求を受けてから応答を返却するまで
    write_api_response_sec: int = Field(default=70, ge=17)
    # 書き込みの API で、要求を受けてからファイルを書き換え始めてよい上限
    write_api_write_deadline_sec: int = Field(default=54, ge=1)
    # git のコマンド 1 回（実測の最長 4.4 秒に、負荷が高い場合の遅延の余裕を加えた値）
    git_sec: int = Field(default=30, ge=1)
    # リビジョンを書き出す `git archive` 1 回（低い負荷では 1.1 秒以下だが、高い負荷で 20 秒を超えた記録があるため、その 3 倍）
    git_archive_sec: int = Field(default=60, ge=1)
    # `update` が実行する更新のコマンド 1 回（`npm install` の実測の最大 30.5 秒の約 4 倍）
    update_command_sec: int = Field(default=120, ge=1, le=240)
    # `update` が実行する mdmark の CLI の確認 1 回
    update_check_sec: int = Field(default=10, ge=1, le=30)
    # 子プロセスの終了
    process_stop_sec: int = Field(default=10, ge=1)
    # 要求の処理の中での、解析結果の保存先の読み書き
    parse_store_load_sec: float = Field(default=0.5, gt=0)
    # 裏の処理での、解析結果の保存先の書き込み 1 回
    parse_store_upkeep_sec: int = Field(default=10, ge=1)
    # フックがサーバーへの接続を待つ上限（サーバーは検証のみを行う）。
    # 2,000 回の実測の最大は 0.016 秒だが、接続の失敗を未起動と判定するため、高い負荷を見込む
    hook_connect_sec: int = Field(default=3, ge=1, le=5)
    # フックがサーバーの応答を待つ上限（サーバーは検証のみを行う）。834 件の実測の最大 2.97 秒の約 3 倍
    hook_request_sec: int = Field(default=10, ge=1, le=20)
    # 管理の MCP が、配信元の読み込みを待つ上限（実測の最長 60 秒の 2 倍）
    admin_mcp_source_load_sec: int = Field(default=120, ge=1, le=240)


# プロセスで使用する値（起動で 1 回差し替える）。
# git の呼び出しと子プロセスの停止は、要求の処理と裏のスレッドの両方から呼ばれ、値は起動の後に変わらないため、
# 呼び出し元ごとの引数にしない
_current = Timeouts()


def configure_timeouts(timeouts: Timeouts) -> None:
    """プロセスで使用する待ち時間の上限を差し替える。"""
    global _current
    _current = timeouts


def current_timeouts() -> Timeouts:
    """プロセスで使用する待ち時間の上限を返却する。"""
    return _current


def timeout_limit(name: TimeoutName) -> tuple[float, str]:
    """名前の指す上限の秒数と、設定のキーを返却する。"""
    seconds = cast("float", getattr(current_timeouts(), name))
    return seconds, f"timeouts.{name}"


def limit_text(seconds: float, key: str) -> str:
    """時間切れのエラーとログに入れる、上限の秒数と設定のキーの文面を作る。"""
    return f"{round(seconds, 1):g} 秒・設定のキー {key}"


def log_long_wait(target: str, elapsed: float, key: str, seconds: float) -> None:
    """上限に対して長くかかった処理の所要時間をログに残す。"""
    if elapsed <= seconds * LONG_WAIT_RATIO:
        return
    logger.info(
        "上限に対して長くかかった（%s・設定のキー %s・上限 %g 秒・所要時間 %.1f 秒）",
        target,
        key,
        seconds,
        elapsed,
    )
