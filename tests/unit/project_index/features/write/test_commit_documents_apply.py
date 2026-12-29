"""書き込みの API の件数の確認の単体テスト。"""

from __future__ import annotations

import pytest

from project_index.features.write.commit_documents_apply import check_commit_documents_size
from project_index.features.write.commit_types import CommitDocumentsRequest
from project_index.features.write.operations import Operation, UpdateOp
from project_index.features.write.types import CommitSpec, DeleteTarget
from project_index.shared.errors import InvalidArgumentError


def _request(writes: int, deletes: int) -> CommitDocumentsRequest:
    """書き込みと削除の件数だけを決めた要求を返す。"""
    operations: list[Operation] = [UpdateOp(op="update", id="a", expected_version="v1")] * writes
    return CommitDocumentsRequest(
        source="sample",
        writes=operations,
        deletes=[DeleteTarget(id="b", expected_version="v1")] * deletes,
        commit=CommitSpec(message="docs: 更新する"),
    )


def test_check_commit_documents_size() -> None:
    """合計が上限までの要求を通す（正常系）。"""
    # 準備
    request = _request(writes=999, deletes=1)
    # 実行・検証
    check_commit_documents_size(request)


def test_check_commit_documents_size_when_too_many() -> None:
    """合計が上限を超える要求を断る（異常系）。"""
    # 準備
    request = _request(writes=1000, deletes=1)
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        check_commit_documents_size(request)
    assert [violation.path for violation in exc_info.value.violations] == ["writes"]
    assert "1〜1000 件" in exc_info.value.violations[0].rule
    assert "今: 1001 件" in exc_info.value.violations[0].rule
