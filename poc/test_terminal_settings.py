"""PoC の成功条件 1〜8 を確認する。"""

from __future__ import annotations

from pathlib import Path

import pytest

from poc.terminal_settings import load, location
from project_index.features.settings.query import load_terminal_config
from project_index.features.settings.types import TerminalConfigInvalidError

ENVS = (
    "PROJECT_INDEX_CONFIG",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "PROJECT_INDEX_PORT",
    "PROJECT_INDEX_STATE_DIR",
    "PROJECT_INDEX_LOG_LEVEL",
    "PROJECT_INDEX_PROMPTS_DIR",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """環境変数を空にし、HOME を一時フォルダにする。"""
    for name in ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"version: '1'\nclone: /tmp/clone\n{body}", encoding="utf-8")
    return path


def test_1_location(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # PROJECT_INDEX_CONFIG
    explicit = _write(tmp_path / "x/settings.yaml", "port: 9101\n")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(explicit))
    assert load()[0].port == 9101
    # XDG_CONFIG_HOME
    monkeypatch.delenv("PROJECT_INDEX_CONFIG")
    _write(tmp_path / "xdg/project-index/settings.yaml", "port: 9102\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert load()[0].port == 9102
    # 相対パスの XDG_CONFIG_HOME は未設定として ~/.config
    _write(tmp_path / "home/.config/project-index/settings.yaml", "port: 9103\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", "rel")
    assert load()[0].port == 9103
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    assert load()[0].port == 9103


def test_2_port_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _write(tmp_path / "s.yaml", "port: 9002\n")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    monkeypatch.setenv("PROJECT_INDEX_PORT", "9001")
    assert load()[0].port == 9001
    monkeypatch.delenv("PROJECT_INDEX_PORT")
    assert load()[0].port == 9002
    _write(path, "")
    assert load()[0].port == 8786


def test_3_state_dir_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _write(tmp_path / "s.yaml", f"state_dir: {tmp_path / 'yaml-state'}\n")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    monkeypatch.setenv("PROJECT_INDEX_STATE_DIR", str(tmp_path / "env-state"))
    assert load()[0].resolved_state_dir == tmp_path / "env-state"
    monkeypatch.delenv("PROJECT_INDEX_STATE_DIR")
    assert load()[0].resolved_state_dir == tmp_path / "yaml-state"
    _write(path, "")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xs"))
    assert load()[0].resolved_state_dir == tmp_path / "xs/project-index"
    monkeypatch.setenv("XDG_STATE_HOME", "rel")
    assert load()[0].resolved_state_dir == tmp_path / "home/.local/state/project-index"


def test_4_log_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _write(tmp_path / "s.yaml", "log_level: ERROR\n")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "WARNING")
    settings, unknown, _ = load()
    assert settings.log_level == "WARNING"
    assert "log_level" not in unknown
    monkeypatch.delenv("PROJECT_INDEX_LOG_LEVEL")
    assert load()[0].log_level == "ERROR"
    _write(path, "")
    assert load()[0].log_level == "INFO"
    _write(path, "log_level: VERBOSE\n")
    with pytest.raises(TerminalConfigInvalidError) as caught:
        load()
    assert [v.path for v in caught.value.violations] == ["log_level"]


@pytest.mark.parametrize("raw", ["abc", "0", "70000"])
def test_5_port_env_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str) -> None:
    path = _write(tmp_path / "s.yaml", "")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    monkeypatch.setenv("PROJECT_INDEX_PORT", raw)
    with pytest.raises(TerminalConfigInvalidError) as caught:
        load()
    assert str(caught.value.message) == f"PROJECT_INDEX_PORT: 1〜65535 の整数にしてください（{raw}）"


@pytest.mark.parametrize(
    "body",
    [
        "port: abc\nsources:\n  - id: a\n",
        "prot: 1\nmindstella: {}\n",
        "sources:\n  - id: a\n    path: /tmp/a\n  - id: b\n    path: /tmp/b\n",
    ],
)
def test_6_same_as_current(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str) -> None:
    path = _write(tmp_path / "s.yaml", body)
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))

    def run(fn):  # noqa: ANN001, ANN202
        try:
            return ("ok", fn())
        except TerminalConfigInvalidError as error:
            return ("error", error.message, [(v.path, v.rule) for v in error.violations])

    current = run(lambda: load_terminal_config(path))
    poc = run(load)
    assert current[0] == poc[0]
    if current[0] == "error":
        assert current[1:] == poc[1:]
    else:
        config = current[1]
        _settings, unknown, data = poc[1]
        assert config.unknown_keys == unknown
        assert len(config.sources) == len(data.get("sources", []))


def test_7_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "none.yaml"
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    with pytest.raises(TerminalConfigInvalidError) as caught:
        load()
    assert caught.value.message == f"{path}: 端末の設定が見つかりません"


def test_8_text_is_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _write(tmp_path / "s.yaml", "port: 9201\n")
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(path))
    text = path.read_text(encoding="utf-8")
    _write(path, "port: 9202\n")
    assert load(text=text)[0].port == 9201
    assert location().config_file == path
