import os
import shutil
import threading
from typing import TYPE_CHECKING

import pytest

from project_index.shared import files as files_module
from project_index.shared.files import replace_file, replace_files

if TYPE_CHECKING:
    from pathlib import Path


def test_replace_file(tmp_path: Path) -> None:
    """内容とパーミッションを保って置き換える（正常系）。"""
    # 準備
    target = tmp_path / "settings.yaml"
    target.write_text("old\n", encoding="utf-8")
    target.chmod(0o600)
    # 実行
    replace_file(target, "a: 1\n")
    # 検証
    assert target.read_text(encoding="utf-8") == "a: 1\n"
    assert target.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob("*.tmp"))


def test_replace_file_when_new_folder(tmp_path: Path) -> None:
    """フォルダを作る（正常系）。"""
    # 準備
    target = tmp_path / "new" / "deep" / "a.yaml"
    # 実行
    replace_file(target, "a: 1\n")
    # 検証
    assert target.read_text(encoding="utf-8") == "a: 1\n"


def test_replace_file_when_deleted_before_copymode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """パーミッションを引き継ぐ直前にファイルが削除されても作成する（正常系）。"""
    # 準備
    target = tmp_path / "a.md"
    target.write_text("old\n", encoding="utf-8")
    real = shutil.copymode

    def interrupting(source: Path, destination: Path) -> None:
        source.unlink()
        real(source, destination)

    monkeypatch.setattr(shutil, "copymode", interrupting)
    # 実行
    replace_file(target, "new\n")
    # 検証
    assert target.read_text(encoding="utf-8") == "new\n"
    assert [item.name for item in tmp_path.iterdir()] == ["a.md"]


def test_replace_file_when_replace_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """置き換えに失敗すると一時ファイルを残さない（異常系）。"""
    # 準備
    target = tmp_path / "a.yaml"
    target.write_text("old\n", encoding="utf-8")

    def failing_replace(src: str, dst: str) -> None:
        msg = "replace failed"
        raise OSError(msg)

    monkeypatch.setattr(os, "replace", failing_replace)
    # 実行・検証
    with pytest.raises(OSError, match="replace failed"):
        replace_file(target, "new\n")
    assert target.read_text(encoding="utf-8") == "old\n"
    assert not list(tmp_path.glob("*.tmp"))


def test_replace_files(tmp_path: Path) -> None:
    """置き換え・作成・削除をまとめて行う（正常系）。"""
    # 準備
    existing = tmp_path / "a.yaml"
    existing.write_text("old\n", encoding="utf-8")
    created = tmp_path / "new" / "b.yaml"
    deleted = tmp_path / "c.yaml"
    deleted.write_text("c\n", encoding="utf-8")
    missing = tmp_path / "d.yaml"
    # 実行
    replace_files({existing: "a: 1\n", created: "b: 1\n", deleted: None, missing: None})
    # 検証
    assert existing.read_text(encoding="utf-8") == "a: 1\n"
    assert created.read_text(encoding="utf-8") == "b: 1\n"
    assert not deleted.exists()
    assert not missing.exists()
    assert not list(tmp_path.rglob("*.tmp"))


def test_replace_files_when_empty() -> None:
    """空の並びは何もしない（正常系）。"""
    # 実行・検証
    replace_files({})


def test_replace_files_when_one_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """1 件の失敗は、開始した分の終了を待ってから送出する（異常系）。"""
    # 準備
    release = threading.Event()
    other_started = threading.Event()
    started: list[str] = []
    finished: list[str] = []

    def fake_replace(path: Path, _content: str) -> None:
        # 1 件目: ほかの 1 件が開始した後に失敗する
        if path.name == "00.yaml":
            other_started.wait(5)
            msg = "replace failed"
            raise OSError(msg)
        # ほか: 合図まで終わらない
        started.append(path.name)
        other_started.set()
        release.wait(5)
        finished.append(path.name)

    monkeypatch.setattr(files_module, "replace_file", fake_replace)
    contents = {tmp_path / f"{index:02}.yaml": "a: 1\n" for index in range(40)}
    timer = threading.Timer(0.3, release.set)
    timer.start()
    # 実行・検証
    with pytest.raises(OSError, match="replace failed"):
        replace_files(contents)
    assert release.is_set()
    assert sorted(finished) == sorted(started)
    assert 1 <= len(started) < 39


def test_file_stamp(tmp_path: Path) -> None:
    """あるファイルは更新日時と大きさ、無いファイルは None（正常系）。"""
    # 準備
    path = tmp_path / "a.yaml"
    path.write_text("abc", encoding="utf-8")
    # 実行
    found = files_module.file_stamp(path)
    missing = files_module.file_stamp(tmp_path / "missing.yaml")
    # 検証
    assert found == (path.stat().st_mtime_ns, 3)
    assert missing is None
