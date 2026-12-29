from __future__ import annotations

from project_index.features.sources.temporary import (
    RETRY_NOTE,
    TemporaryViolation,
    temporary_reason,
    temporary_violation,
    with_note,
)
from project_index.shared.errors import Violation
from tests.unit.project_index.conftest import git_timeout


def test_temporary_violation() -> None:
    """git の引数と上限の秒数を理由に含める（正常系）。"""
    # 準備
    error = git_timeout("rev-parse", "--show-toplevel")
    # 実行
    result = temporary_violation("sources[0]", error)
    # 検証
    assert result.path == "sources[0]"
    assert (
        result.rule
        == "一時的な理由で読み込みに失敗しました（git rev-parse --show-toplevel: 30 秒・設定のキー timeouts.git_sec を超えたため止めました）"
    )
    assert result.fix == ""


def test_with_note() -> None:
    """一時的な失敗のみに案内を追加する（正常系）。"""
    # 準備
    temporary = TemporaryViolation(path="sources[0]", rule="一時的な失敗")
    broken = Violation(path="documents[0].paths", rule="必須のキーが無い")
    # 実行
    noted = with_note(temporary, RETRY_NOTE)
    same = with_note(broken, RETRY_NOTE)
    # 検証
    assert isinstance(noted, TemporaryViolation)
    assert noted.rule == "一時的な失敗。自動で再試行します"
    assert same is broken


def test_temporary_reason() -> None:
    """最初の一時的な失敗を理由にする（正常系）。"""
    # 準備
    broken = Violation(path="documents[0].paths", rule="必須のキーが無い")
    first = TemporaryViolation(path="documents[1].schema", rule="失敗 1")
    second = TemporaryViolation(path="documents[2].schema", rule="失敗 2")
    # 実行・検証
    assert temporary_reason([broken, first, second]) == "documents[1].schema: 失敗 1"
    assert temporary_reason([broken]) is None
