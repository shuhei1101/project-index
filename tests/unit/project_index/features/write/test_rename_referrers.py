"""改名した文書の参照元の書き換えの単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.write.rename_plan import RenamePlan
from project_index.features.write.rename_referrers import rewrite_referrers
from project_index.shared.errors import WriteDeadlineExceededError
from tests.unit.project_index.features.write.conftest import FakeChecker, expire_when

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession

NOW = datetime(2026, 12, 22, tzinfo=UTC)
PLAN = RenamePlan(old_id="old-id", new_id="new-id", file_path="rules/old-id.yaml", moved=None)


def test_rewrite_referrers_when_deadline_passed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """参照元の書き換えの途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    related = "related:\n  - to: old-id\n    type: references\n"
    session = make_session(
        {
            "rules/a.yaml": f"id: a\nname: A\n{related}",
            "rules/b.yaml": f"id: b\nname: B\n{related}",
            "rules/c.yaml": f"id: c\nname: C\n{related}",
        }
    )
    expire_when(session, lambda: bool(session.pending))
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        rewrite_referrers(session, cast("DocumentChecker", FakeChecker()), PLAN, 0, NOW)
    assert list(session.pending) == ["rules/a.yaml"]


def test_rewrite_referrers_when_deadline_passed_in_records(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """`records` の要素の記録の途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    related = "    related:\n      - to: old-id\n        type: references\n"
    session = make_session(
        {
            "files/index.yaml": (
                f"files:\n  - id: f1\n    name: F1\n{related}  - id: f2\n    name: F2\n{related}"
            )
        }
    )
    expire_when(session, lambda: bool(session.pending))
    checker = FakeChecker()
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        rewrite_referrers(session, cast("DocumentChecker", checker), PLAN, 0, NOW)
    assert checker.checked == ["f1"]
