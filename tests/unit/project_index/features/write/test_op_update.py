"""`update`・`replace` の操作の適用の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.write import op_update as op_update_module
from project_index.features.write.op_update import apply_update
from project_index.features.write.operations import ReplaceOp
from project_index.shared.errors import ValidationFailedError
from project_index.shared.yaml_io import YamlLoadError, load_roundtrip
from tests.unit.project_index.features.write.conftest import UNDATED, FakeChecker

if TYPE_CHECKING:
    from collections.abc import Callable

    from ruamel.yaml.comments import CommentedMap

    from project_index.features.validation.service import DocumentChecker
    from project_index.features.write.session import WriteSession

NOW = datetime(2026, 12, 29, tzinfo=UTC)
CONTENT = "id: a\nname: 新\n"
BROKEN = "id: [a\n"


def _replace(session: WriteSession, content: str) -> None:
    operation = ReplaceOp(
        op="replace", id="a", expected_version=session.docs["a"].version, content=content
    )
    apply_update(session, cast("DocumentChecker", FakeChecker()), operation, 0, {}, NOW)


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [pytest.param({CONTENT: None}, 0, id="recorded"), pytest.param({}, 1, id="not_recorded")],
)
def test_apply_update_when_content_checked(
    make_session: Callable[..., WriteSession],
    monkeypatch: pytest.MonkeyPatch,
    recorded: dict[str, YamlLoadError | None],
    expected: int,
) -> None:
    """確認済みの content を読み込み直さない（正常系）。"""
    # 準備
    session = make_session({"undated/a.yaml": "id: a\nname: 旧\n"}, (UNDATED,))
    session.checks.content_errors.update(recorded)
    loads: list[str] = []

    def counting(text: str, *, file: str | None = None) -> CommentedMap:
        loads.append(text)
        return load_roundtrip(text, file=file)

    monkeypatch.setattr(op_update_module, "load_roundtrip", counting)
    before = session.snapshot()
    # 実行
    _replace(session, CONTENT)
    session.restore(before)
    _replace(session, CONTENT)
    # 検証
    assert len(loads) == expected
    assert session.pending == {"undated/a.yaml": CONTENT}


def test_apply_update_when_content_error_recorded(
    make_session: Callable[..., WriteSession],
) -> None:
    """記録した誤りから、直接の読み込みと同じ違反を返却する（異常系）。"""
    # 準備
    session = make_session({"undated/a.yaml": "id: a\nname: 旧\n"}, (UNDATED,))
    with pytest.raises(ValidationFailedError) as direct:
        _replace(session, BROKEN)
    with pytest.raises(YamlLoadError) as loaded:
        load_roundtrip(BROKEN)
    error = loaded.value
    recorded = make_session({"undated/a.yaml": "id: a\nname: 旧\n"}, (UNDATED,))
    recorded.checks.content_errors[BROKEN] = YamlLoadError(
        error.reason, line=error.line, column=error.column
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as raised:
        _replace(recorded, BROKEN)
    assert raised.value.violations == direct.value.violations
    assert raised.value.violations[0].path == "content"
