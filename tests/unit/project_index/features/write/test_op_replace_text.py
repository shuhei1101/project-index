"""`replace_text` の操作の適用の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.search.types import Condition
from project_index.features.write.op_replace_text import apply_replace_text
from project_index.features.write.operations import ReplaceTextOp
from project_index.shared.errors import WriteDeadlineExceededError
from tests.unit.project_index.features.write.conftest import FakeChecker, expire_when

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession


def test_apply_replace_text_when_deadline_passed(
    make_session: Callable[[dict[str, str]], WriteSession],
) -> None:
    """該当する文書の置換の途中で期限を過ぎたら止める（異常系）。"""
    # 準備
    session = make_session(
        {
            "rules/a.yaml": "id: a\nname: 旧\n",
            "rules/b.yaml": "id: b\nname: 旧\n",
            "rules/c.yaml": "id: c\nname: 旧\n",
        }
    )
    expire_when(session, lambda: bool(session.pending))
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="id", op="eq", values=["a", "b", "c"]),
        old="旧",
        new="新",
    )
    now = datetime(2026, 12, 22, tzinfo=UTC)
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        apply_replace_text(session, cast("DocumentChecker", FakeChecker()), operation, 0, now)
    assert list(session.pending) == ["rules/a.yaml"]
