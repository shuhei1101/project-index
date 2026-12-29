"""1 回のツールの呼び出しの期限と、要求ごとの待ちの上限。"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.shared.errors import WriteDeadlineExceededError
from project_index.shared.timeouts import limit_text, timeout_limit

if TYPE_CHECKING:
    from collections.abc import Generator

    from project_index.shared.timeouts import TimeoutName

logger = logging.getLogger(__name__)

# 応答の上限を持つ要求の中で、止めた子プロセスの終了の処理のために、上限の前に残す秒数
STOP_RESERVE_SEC = 3
# 応答の上限を持つ要求の中で、SIGTERM の後に確保する最小の猶予の秒数
TERM_GRACE_SEC = 2


@dataclass(frozen=True, slots=True, kw_only=True)
class Deadline:
    """要求を受けた時刻から決めた秒数の後の時刻と、そこまでの残りの時間。"""

    limit_sec: float
    started: float
    # 秒数を持つ設定のキー（時間切れの表示に使用する）
    key: str
    # 壁時計ではなく単調な時計の秒で比べる
    clock: Callable[[], float] = time.monotonic

    def remaining(self) -> float:
        """期限までの残りの秒数を返す（過ぎていれば 0）。"""
        return max(0.0, self.started + self.limit_sec - self.clock())

    def cap(self, timeout_sec: float) -> float:
        """スクリプトの制限時間を、期限までの残りの時間との短い方にする。"""
        return min(timeout_sec, self.remaining())

    def limited(self, seconds: float, key: str) -> tuple[float, str]:
        """指定した上限と、期限までの残りの時間の短い方を、原因の設定のキーとともに返却する。"""
        remaining = self.remaining()
        return (remaining, self.key) if remaining < seconds else (seconds, key)

    def check(self) -> None:
        """期限を過ぎていれば書き込みの期限の超過を送る。"""
        if self.remaining() > 0:
            return
        next_step = "検査のスクリプトの所要時間を確認してから再実行してください"
        raise self.exceeded(next_step)

    def exceeded(self, next_step: str) -> WriteDeadlineExceededError:
        """書き込みの期限の超過の例外を、次の手順の文面を添えて作り、ログに残す（送らない）。"""
        elapsed = round(self.clock() - self.started, 1)
        logger.warning(
            "書き込みの期限を超えた（%s・経過 %g 秒）",
            limit_text(self.limit_sec, self.key),
            elapsed,
        )
        return WriteDeadlineExceededError(
            message=(
                f"書き込みの期限（{limit_text(self.limit_sec, self.key)}）を超えたため、"
                f"ファイルを書き換えずに止めました（経過 {elapsed:g} 秒）"
            ),
            deadline_sec=self.limit_sec,
            elapsed_sec=elapsed,
            limit_key=self.key,
            next_steps=[next_step],
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class CallLimits:
    """1 回のツールの呼び出しの書き込みの期限と応答の上限。"""

    write_deadline: Deadline
    respond_by: Deadline


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestLimits:
    """1 つの要求の中の、配信元の読み込みの待ちと応答の上限。"""

    # 配信元の行とワークツリーの読み込みを待つ合計の期限
    source_load: Deadline
    # 文書の MCP と書き込みの API のみが持つ
    respond_by: Deadline | None = None


_request_limits: ContextVar[RequestLimits | None] = ContextVar("request_limits", default=None)


def start_deadline(name: TimeoutName, *, started: float | None = None) -> Deadline:
    """待ち時間の上限の名前から、期限を作る（`started` を省けば今から数える）。"""
    seconds, key = timeout_limit(name)
    return Deadline(
        limit_sec=seconds, started=time.monotonic() if started is None else started, key=key
    )


@contextlib.contextmanager
def request_limits(limits: RequestLimits | None) -> Generator[None]:
    """要求の待ちの上限を、今の文脈に設定する（`None` は、呼び出した要求の上限から外す）。"""
    token = _request_limits.set(limits)
    try:
        yield
    finally:
        _request_limits.reset(token)


def current_request_limits() -> RequestLimits | None:
    """今の文脈の要求の待ちの上限を返却する（要求の外と裏の処理では `None`）。"""
    return _request_limits.get()


def _respond_by() -> Deadline | None:
    """今の要求の応答の上限を返却する（要求の外と、上限を持たない要求では `None`）。"""
    limits = current_request_limits()
    return None if limits is None else limits.respond_by


def wait_limit(seconds: float, key: str) -> tuple[float, str]:
    """処理の上限を、応答の上限までの残りから終了の処理の時間を差し引いた範囲に収める。"""
    respond_by = _respond_by()
    if respond_by is None:
        return seconds, key
    available = max(0.0, respond_by.remaining() - STOP_RESERVE_SEC)
    return (available, respond_by.key) if available < seconds else (seconds, key)


def source_load_deadline() -> Deadline:
    """配信元の読み込みを待つ期限を返却する（要求の外では今から数える）。"""
    limits = current_request_limits()
    return start_deadline("source_load_sec") if limits is None else limits.source_load


def stop_limits() -> tuple[float, float]:
    """子プロセスの SIGTERM の後と、SIGKILL の後に待つ秒数を返却する。"""
    stop_sec, _ = timeout_limit("process_stop_sec")
    respond_by = _respond_by()
    if respond_by is None:
        return stop_sec, stop_sec
    collect_sec = STOP_RESERVE_SEC - TERM_GRACE_SEC
    grace_sec = max(TERM_GRACE_SEC, respond_by.remaining() - collect_sec)
    return min(grace_sec, stop_sec), collect_sec
