from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING, Any

import pytest

from project_index import commands as commands_module
from project_index.commands import (
    run_migrate,
)
from project_index.shared.yaml_io import load_yaml as load_yaml_value

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def load_yaml(text: str) -> Any:
    """形の分かっている YAML の文字列を読む。"""
    return load_yaml_value(text)


def _write_settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> Path:
    """端末の設定を書いて `PROJECT_INDEX_CONFIG` に入れ、そのパスを返す。"""
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    return path


def _migrate_args(**overrides: Any) -> argparse.Namespace:
    """`migrate` の解析結果を作る。"""
    values: dict[str, Any] = {
        "plan": False,
        "record": False,
        "source": None,
        "allow_destructive": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


SETTINGS_V1 = 'version: "1"\nclone: /x\nlog_dir: /logs\n'


@pytest.mark.usefixtures("settings_version_2")
def test_run_migrate_when_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write_steps: Callable[..., None],
) -> None:
    """当てる手順を表示するだけで書き換えない（正常系）。"""
    # 準備
    settings = _write_settings_file(tmp_path, monkeypatch, SETTINGS_V1)
    write_steps(
        "settings",
        "2",
        [
            {"op": "rename", "path": "log_dir", "to": "state_dir", "description": "改名"},
            {"op": "delete", "path": "legacy", "description": "削除"},
        ],
    )
    # 実行
    code = run_migrate(_migrate_args(plan=True))
    # 検証
    assert code == 0
    assert capsys.readouterr().out.splitlines() == ["2: 改名", "2: 削除 [destructive]"]
    assert settings.read_text(encoding="utf-8") == SETTINGS_V1


@pytest.mark.usefixtures("settings_version_2")
def test_run_migrate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write_steps: Callable[..., None],
) -> None:
    """手順を当ててバックアップを取る（正常系）。"""
    # 準備
    settings = _write_settings_file(tmp_path, monkeypatch, SETTINGS_V1)
    write_steps(
        "settings",
        "2",
        [{"op": "rename", "path": "log_dir", "to": "state_dir", "description": "改名"}],
    )
    # 実行
    code = run_migrate(_migrate_args())
    # 検証
    assert code == 0
    assert load_yaml(settings.read_text(encoding="utf-8")) == {
        "version": "2",
        "clone": "/x",
        "state_dir": "/logs",
    }
    assert "settings.yaml.bak-" in capsys.readouterr().out


def test_run_migrate_when_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """同じバージョンなら何もしない（正常系）。"""
    # 準備
    settings = _write_settings_file(tmp_path, monkeypatch, SETTINGS_V1)
    # 実行
    code = run_migrate(_migrate_args())
    # 検証
    assert code == 0
    assert "移し替えは要りません" in capsys.readouterr().out
    assert list(settings.parent.glob("*.bak-*")) == []


@pytest.mark.usefixtures("settings_version_2")
def test_run_migrate_when_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_steps: Callable[..., None]
) -> None:
    """`--record` は version だけを書き換える（正常系）。"""
    # 準備
    settings = _write_settings_file(tmp_path, monkeypatch, SETTINGS_V1)
    write_steps(
        "settings",
        "2",
        [{"op": "rename", "path": "log_dir", "to": "state_dir", "description": "改名"}],
    )
    # 実行
    code = run_migrate(_migrate_args(record=True))
    # 検証
    assert code == 0
    assert load_yaml(settings.read_text(encoding="utf-8")) == {
        "version": "2",
        "clone": "/x",
        "log_dir": "/logs",
    }


@pytest.mark.usefixtures("settings_version_2")
def test_run_migrate_when_destructive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write_steps: Callable[..., None],
) -> None:
    """破壊的な手順で止める（異常系）。"""
    # 準備
    settings = _write_settings_file(tmp_path, monkeypatch, SETTINGS_V1)
    write_steps("settings", "2", [{"op": "delete", "path": "log_dir", "description": "削除"}])
    # 実行
    code = run_migrate(_migrate_args())
    # 検証
    assert code == 5
    assert "--allow-destructive" in capsys.readouterr().err
    assert settings.read_text(encoding="utf-8") == SETTINGS_V1


def test_run_migrate_when_newer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """新しすぎる設定を書き換えない（異常系）。"""
    # 準備
    text = 'version: "9"\nclone: /x\n'
    settings = _write_settings_file(tmp_path, monkeypatch, text)
    # 実行
    code = run_migrate(_migrate_args())
    # 検証
    assert code == 6
    assert "project-index を更新してください" in capsys.readouterr().err
    assert settings.read_text(encoding="utf-8") == text


def test_run_migrate_when_config_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """対象が無い（異常系）。"""
    # 準備
    missing = tmp_path / "missing" / "project-index.yaml"
    # 実行
    code = run_migrate(_migrate_args(source=str(missing)))
    # 検証
    assert code == 2
    assert str(missing) in capsys.readouterr().err


def _files_args(**overrides: Any) -> argparse.Namespace:
    """`files` の解析結果を作る。"""
    values: dict[str, Any] = {"root": "", "paths": ["src/**"], "exclude": [], "exclude_path": []}
    values.update(overrides)
    return argparse.Namespace(**values)


def test_run_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """載せるファイルを 1 行ずつ出す（正常系）。"""
    # 準備
    write_files(tmp_path, {"src/a.py": "a = 1\n"})
    (tmp_path / "src/logo.png").write_bytes(b"\x00PNG\r\n")
    # 実行
    code = commands_module.run_files(_files_args(root=str(tmp_path), paths=["src/**"], exclude=[]))
    # 検証
    assert code == 0
    assert capsys.readouterr().out == "src/a.py\n"


def test_run_files_when_exclude_path_given(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """除外のパスを渡す（正常系）。"""
    # 準備
    write_files(tmp_path, {"src/a.py": "a = 1\n", "content/prompts/p.yaml": "id: p\n"})
    # 実行
    code = commands_module.run_files(
        _files_args(
            root=str(tmp_path),
            paths=["**"],
            exclude=[],
            exclude_path=["content/prompts/**/*.yaml"],
        )
    )
    # 検証
    assert code == 0
    assert capsys.readouterr().out == "src/a.py\n"


def test_run_files_when_root_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """フォルダが無い（異常系）。"""
    # 準備
    missing = tmp_path / "missing"
    # 実行
    code = commands_module.run_files(_files_args(root=str(missing)))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert str(missing) in captured.err


def _outline_args(**overrides: Any) -> argparse.Namespace:
    """`outline` の解析結果を作る。"""
    values: dict[str, Any] = {"root": "", "paths": ["docs/**"], "exclude": []}
    values.update(overrides)
    return argparse.Namespace(**values)


def _changed_args(**overrides: Any) -> argparse.Namespace:
    """`changed` の解析結果を作る。"""
    values: dict[str, Any] = {"root": "", "files_yaml": "files.yaml"}
    values.update(overrides)
    return argparse.Namespace(**values)


def _checkpoint_args(**overrides: Any) -> argparse.Namespace:
    """`checkpoint` の解析結果を作る。"""
    values: dict[str, Any] = {"root": "", "files_yaml": "files.yaml", "reviewed": []}
    values.update(overrides)
    return argparse.Namespace(**values)


def test_run_outline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """1 ファイル 1 行の JSON を出す（正常系）。"""
    # 準備
    write_files(tmp_path, {"docs/a.md": "# a\n", "docs/b.md": "# b\n"})
    # 実行
    code = commands_module.run_outline(
        _outline_args(root=str(tmp_path), paths=["docs/**"], exclude=[])
    )
    # 検証
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert [json.loads(line)["path"] for line in lines] == ["docs/a.md", "docs/b.md"]


def test_run_outline_when_root_not_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """フォルダが無い（異常系）。"""
    # 準備
    missing = tmp_path / "missing"
    # 実行
    code = commands_module.run_outline(_outline_args(root=str(missing)))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert str(missing) in captured.err


def test_run_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """起点とファイルを JSON で出す（正常系）。"""
    # 準備
    from project_index.features.checkpoint.types import BaseKind, ChangedBase, ChangedResult

    result = ChangedResult(
        base=ChangedBase(kind=BaseKind.CHECKPOINT_COMMIT, value="abc"), files=("a.md",)
    )
    monkeypatch.setattr(
        "project_index.features.checkpoint.changed.find_changed",
        lambda root, files_yaml: result,  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    )
    # 実行
    code = commands_module.run_changed(_changed_args(root=str(tmp_path)))
    # 検証
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {
        "base": {"kind": "checkpoint_commit", "value": "abc"},
        "files": ["a.md"],
    }
    assert captured.err == ""


def test_run_changed_when_commit_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """起点を切り替えた旨を出す（正常系）。"""
    # 準備
    from project_index.features.checkpoint.types import BaseKind, ChangedBase, ChangedResult

    result = ChangedResult(
        base=ChangedBase(kind=BaseKind.FILES_YAML_COMMIT, value="def"),
        files=(),
        missing_commit="dead",
    )
    monkeypatch.setattr(
        "project_index.features.checkpoint.changed.find_changed",
        lambda root, files_yaml: result,  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    )
    # 実行
    code = commands_module.run_changed(_changed_args(root=str(tmp_path)))
    # 検証
    err = capsys.readouterr().err
    assert code == 0
    assert "dead" in err
    assert "files_yaml_commit" in err


def test_run_changed_when_files_yaml_not_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """管理用の YAML が無い（異常系）。"""
    # 実行
    code = commands_module.run_changed(_changed_args(root=str(tmp_path), files_yaml="missing.yaml"))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "missing.yaml" in captured.err


def test_run_changed_when_checkpoint_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """壊れた checkpoint（異常系）。"""

    # 準備
    def _raise(root: Path, files_yaml: str) -> None:
        msg = "checked_at: ISO 8601 の日時"
        raise ValueError(msg)

    monkeypatch.setattr("project_index.features.checkpoint.changed.find_changed", _raise)
    # 実行
    code = commands_module.run_changed(_changed_args(root=str(tmp_path)))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "checked_at" in captured.err


def test_run_checkpoint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """記録した値を JSON で出す（正常系）。"""
    # 準備
    from project_index.features.checkpoint.types import Checkpoint

    calls: list[dict[str, Any]] = []

    def _record(root: Path, files_yaml: str, *, reviewed: list[str], now: Any) -> Checkpoint:
        calls.append({"reviewed": reviewed, "now": now})
        return Checkpoint(commit="abc", reviewed=(), checked_at=None)

    monkeypatch.setattr("project_index.features.checkpoint.record.record_checkpoint", _record)
    # 実行
    code = commands_module.run_checkpoint(_checkpoint_args(root=str(tmp_path)))
    # 検証
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {"commit": "abc", "reviewed": []}
    assert calls[0]["now"].tzinfo is not None


def test_run_checkpoint_when_files_yaml_not_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """管理用の YAML が無い（異常系）。"""
    # 実行
    code = commands_module.run_checkpoint(
        _checkpoint_args(root=str(tmp_path), files_yaml="missing.yaml")
    )
    # 検証
    assert code == 2
    assert "missing.yaml" in capsys.readouterr().err


def test_run_checkpoint_when_reviewed_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """見直したファイルが無い（異常系）。"""
    # 準備
    (tmp_path / "files.yaml").write_text("files: []\n", encoding="utf-8")
    # 実行
    code = commands_module.run_checkpoint(
        _checkpoint_args(root=str(tmp_path), reviewed=["missing.md"])
    )
    # 検証
    assert code == 2
    assert "missing.md" in capsys.readouterr().err


def _links_args(**overrides: Any) -> argparse.Namespace:
    """`links` の解析結果を作る。"""
    values: dict[str, Any] = {"root": "", "paths": ["docs/**"], "exclude": []}
    values.update(overrides)
    return argparse.Namespace(**values)


def _skew_args(**overrides: Any) -> argparse.Namespace:
    """`skew` の解析結果を作る。"""
    values: dict[str, Any] = {
        "root": "",
        "files_yaml": ["files.yaml"],
        "draft": None,
        "only_draft": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_run_links(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """1 ファイル 1 行の JSON を出す（正常系）。"""
    # 準備
    write_files(tmp_path, {"docs/a.md": "[B](./b.md)\n", "docs/b.md": "# b\n"})
    # 実行
    code = commands_module.run_links(_links_args(root=str(tmp_path), paths=["docs/**"], exclude=[]))
    # 検証
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert [json.loads(line) for line in lines] == [
        {"path": "docs/a.md", "targets": [{"path": "docs/b.md", "via": "link"}]}
    ]


def test_run_links_when_root_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """フォルダが無い（異常系）。"""
    # 準備
    missing = tmp_path / "missing"
    # 実行
    code = commands_module.run_links(_links_args(root=str(missing)))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert str(missing) in captured.err


def test_run_skew(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """偏りを JSON で出す（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "files.yaml": (
                "files:\n"
                "  - path: a.md\n"
                "    description: 設定の読み込みを受け持つ\n"
                "    tags: [topic:x]\n"
                "  - path: b.md\n"
                "    description: 画面の部品の並びを受け持つ\n"
                "  - path: c.md\n"
                "    description: 検索の条件の解釈を受け持つ\n"
            )
        },
    )
    # 実行
    code = commands_module.run_skew(
        _skew_args(root=str(tmp_path), files_yaml=["files.yaml"], draft=None, only_draft=False)
    )
    # 検証
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["rows"] == 3
    assert output["singleton_tags"] == [{"tag": "topic:x", "path": "a.md"}]
    assert output["dominant_tags"] == []


def test_run_skew_when_input_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """管理用の YAML が無い（異常系）。"""
    # 準備
    missing = "missing/files.yaml"
    # 実行
    code = commands_module.run_skew(_skew_args(root=str(tmp_path), files_yaml=[missing]))
    # 検証
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert missing in captured.err
