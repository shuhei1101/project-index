from __future__ import annotations

import json
from typing import TYPE_CHECKING

import restart_check

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from project_index.shared.json_types import YamlObject

COMMIT = "c1"


def _source(source_id: str, status: str = "serving", *excluded: str) -> YamlObject:
    """`status` の応答の配信元 1 件を作る（除外した行が無ければキーを持たない）。"""
    source: YamlObject = {"id": source_id, "status": status}
    if excluded:
        source["excluded_rows"] = [
            {"index": index, "kind": kind, "errors": [f"documents[{index}].schema: 時間切れ"]}
            for index, kind in enumerate(excluded)
        ]
    if status == "not_served":
        source["errors"] = ["sources[0]: 時間切れ"]
    return source


def _status(*sources: YamlObject, loading: bool = False) -> YamlObject:
    """`status` の応答を作る。"""
    return {"commit": COMMIT, "loading": loading, "sources": [*sources]}


def _serve(monkeypatch: pytest.MonkeyPatch, *statuses: YamlObject) -> None:
    """状態の取得を、決めた応答を順に返却する偽物にする（最後の応答を繰り返す）。"""
    remaining = list(statuses)

    def fetch_status() -> YamlObject:
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    monkeypatch.setattr(restart_check, "fetch_status", fetch_status)
    monkeypatch.setattr(restart_check, "INTERVAL_SEC", 0)


def test_main_when_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """状態を記録する（正常系）。"""
    # 準備
    _serve(monkeypatch, _status(_source("a"), _source("b", "serving", "specs")))
    file = tmp_path / "before.json"
    # 実行
    code = restart_check.main(["record", str(file)])
    # 検証
    assert code == 0
    assert json.loads(file.read_text(encoding="utf-8")) == {"a": [], "b": ["specs"]}


def test_main_when_recovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """待つ間に配信に戻る（正常系）。"""
    # 準備
    _serve(monkeypatch, _status(_source("a", "not_served")), _status(_source("a")))
    file = tmp_path / "before.json"
    file.write_text('{"a": []}', encoding="utf-8")
    # 実行・検証
    assert restart_check.main(["verify", str(file), "--commit", COMMIT]) == 0


def test_main_when_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """配信しなくなった配信元を失敗にする（異常系）。"""
    # 準備
    _serve(monkeypatch, _status(_source("a", "not_served")))
    monkeypatch.setattr(restart_check, "WAIT_SEC", 0)
    file = tmp_path / "before.json"
    file.write_text('{"a": []}', encoding="utf-8")
    # 実行
    code = restart_check.main(["verify", str(file), "--commit", COMMIT])
    # 検証
    assert code == 1
    assert "a: 配信していない（not_served: sources[0]: 時間切れ）" in capsys.readouterr().out


def test_main_when_loading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """起動の読み込みの間は記録しない（異常系）。"""
    # 準備
    _serve(monkeypatch, _status(_source("a"), loading=True))
    file = tmp_path / "before.json"
    # 実行・検証
    assert restart_check.main(["record", str(file)]) == 1
    assert not file.exists()


def test_baseline() -> None:
    """配信中の配信元のみを取り出す（正常系）。"""
    # 準備
    status = _status(
        _source("a"),
        _source("b", "serving", "specs"),
        _source("c", "not_served"),
        _source("d", "disabled"),
    )
    # 実行・検証
    assert restart_check.baseline(status) == {"a": [], "b": ["specs"]}


def test_regressions() -> None:
    """停止と除外の増加を検出する（異常系）。"""
    # 準備
    before = {"a": [], "b": ["specs"], "c": [], "d": []}
    status = _status(
        _source("a", "not_served"), _source("b", "serving", "specs", "notes"), _source("c")
    )
    # 実行
    result = restart_check.regressions(before, status)
    # 検証
    assert result == [
        "a: 配信していない（not_served: sources[0]: 時間切れ）",
        "b: 除外した行が増えた（notes: documents[1].schema: 時間切れ）",
        "d: 端末の設定の一覧に無い",
    ]


def test_regressions_when_improved() -> None:
    """再起動の前から配信していない配信元と、減った除外を失敗にしない（正常系）。"""
    # 準備
    status = _status(_source("a"), _source("e", "not_served"))
    # 実行・検証
    assert restart_check.regressions({"a": ["specs"]}, status) == []
