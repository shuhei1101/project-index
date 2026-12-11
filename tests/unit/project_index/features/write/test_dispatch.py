"""操作の振り分けと書き込みの前後の確認の単体テスト。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.sources.types import (
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.write import dispatch as dispatch_module
from project_index.features.write.dispatch import run_generators
from project_index.shared.child_process import ScriptResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target

CONFIG_COMMIT = "1111111111111111111111111111111111111111"


@pytest.fixture
def recorded_ats(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """リビジョンを指定したスクリプトの実行を差し替え、受け取った `at` を記録する並びを返却する。"""
    ats: list[object] = []

    def fake_run_script_at(run: Sequence[str], **kwargs: object) -> ScriptResult:
        ats.append(kwargs.get("at"))
        return ScriptResult(stdout="", stderr="")

    monkeypatch.setattr(dispatch_module, "run_script_at", fake_run_script_at)
    return ats


@pytest.fixture
def generator_source(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """`config_commit` を持つ Git の配信元（生成 `index` を 1 つ持つ）を返す。"""
    root = tmp_path / "sample"
    config = make_source_config(
        generators=[ScriptEntry(id="index", run=["python3", "scripts/index.py"])]
    )
    return make_served_source(
        root=root,
        config=config,
        is_git=True,
        repo_root=root,
        main_root=root,
        config_commit=CONFIG_COMMIT,
    )


def _table() -> DocumentTable:
    """`after_write` に生成 `index` を持つ種類の行を返却する。"""
    return DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        after_write=["index"],
    )


def test_run_generators_when_config_commit(
    generator_source: ServedSource,
    make_target: Callable[..., Target],
    recorded_ats: list[object],
) -> None:
    """クローン本体の書く場所は commit のスクリプトで生成を動かす（正常系）。"""
    # 準備
    target = make_target(generator_source)
    # 実行
    run_generators(target, [_table()], [Path("docs/rule/doc-1.yaml")], timeout_sec=10)
    # 検証
    assert recorded_ats == [(generator_source.root, CONFIG_COMMIT)]


def test_run_generators_when_worktree(
    tmp_path: Path,
    generator_source: ServedSource,
    make_target: Callable[..., Target],
    recorded_ats: list[object],
) -> None:
    """ワークツリーの書く場所は作業ツリーのスクリプトで生成を動かす（正常系）。"""
    # 準備
    worktree = tmp_path / "sample" / ".claude" / "worktrees" / "x"
    target = make_target(generator_source, base=worktree, worktree=worktree)
    # 実行
    run_generators(target, [_table()], [Path("docs/rule/doc-1.yaml")], timeout_sec=10)
    # 検証
    assert recorded_ats == [None]
