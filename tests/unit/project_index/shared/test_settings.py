from __future__ import annotations

from pathlib import Path

import pytest

from project_index.shared.settings import SettingsEnvInvalidError, load_settings

ENV_NAMES = (
    "PROJECT_INDEX_CONFIG",
    "PROJECT_INDEX_PORT",
    "PROJECT_INDEX_STATE_DIR",
    "PROJECT_INDEX_LOG_LEVEL",
    "PROJECT_INDEX_PROMPTS_DIR",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "port",
    "state_dir",
    "log_level",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings が参照する環境変数を空にし、HOME を /home/u にする。"""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/home/u")


def _set_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    """環境変数を並べて入れる。"""
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_config_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """環境変数の値（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", "/tmp/x/settings.yaml")
    # 実行
    result = load_settings().config_file
    # 検証
    assert result == Path("/tmp/x/settings.yaml")


def test_config_file_when_xdg_config_home_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """XDG_CONFIG_HOME の下（正常系）。"""
    # 準備
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/c")
    # 実行
    result = load_settings().config_file
    # 検証
    assert result == Path("/tmp/c/project-index/settings.yaml")


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({}, id="unset"),
        pytest.param({"XDG_CONFIG_HOME": ""}, id="empty"),
        pytest.param({"XDG_CONFIG_HOME": "rel"}, id="relative"),
    ],
)
def test_config_file_when_unset_or_relative(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    """未設定・空・相対パスは既定（正常系）。"""
    # 準備
    _set_env(monkeypatch, env)
    # 実行
    result = load_settings().config_file
    # 検証
    assert result == Path("/home/u/.config/project-index/settings.yaml")


def test_resolved_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """環境変数が端末の設定より優先（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_STATE_DIR", "/tmp/b")
    # 実行
    with_env = load_settings({"state_dir": "/tmp/a"}).resolved_state_dir
    monkeypatch.delenv("PROJECT_INDEX_STATE_DIR")
    without_env = load_settings({"state_dir": "/tmp/a"}).resolved_state_dir
    # 検証
    assert with_env == Path("/tmp/b")
    assert without_env == Path("/tmp/a")


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param({"XDG_STATE_HOME": "/tmp/c"}, Path("/tmp/c/project-index"), id="absolute"),
        pytest.param(
            {"XDG_STATE_HOME": ""}, Path("/home/u/.local/state/project-index"), id="empty"
        ),
        pytest.param(
            {"XDG_STATE_HOME": "rel"}, Path("/home/u/.local/state/project-index"), id="relative"
        ),
        pytest.param({}, Path("/home/u/.local/state/project-index"), id="unset"),
    ],
)
def test_resolved_state_dir_when_unset(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: Path
) -> None:
    """XDG_STATE_HOME と既定（正常系）。"""
    # 準備
    _set_env(monkeypatch, env)
    # 実行
    result = load_settings().resolved_state_dir
    # 検証
    assert result == expected


def test_load_settings_port_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """ポートの順（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", "9001")
    # 実行
    with_env = load_settings({"port": 9002}).port
    monkeypatch.delenv("PROJECT_INDEX_PORT")
    file_only = load_settings({"port": 9002}).port
    neither = load_settings().port
    # 検証
    assert (with_env, file_only, neither) == (9001, 9002, 8786)


def test_load_settings_log_level_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """ログのレベルの順（正常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "WARNING")
    # 実行
    with_env = load_settings({"log_level": "ERROR"}).log_level
    monkeypatch.delenv("PROJECT_INDEX_LOG_LEVEL")
    file_only = load_settings({"log_level": "ERROR"}).log_level
    neither = load_settings().log_level
    # 検証
    assert (with_env, file_only, neither) == ("WARNING", "ERROR", "INFO")


def test_load_settings_when_xdg_and_prompts_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """XDG・プロンプトの環境変数を参照する（正常系）。"""
    # 準備
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/c")
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/s")
    monkeypatch.setenv("PROJECT_INDEX_PROMPTS_DIR", "/tmp/p")
    # 実行
    result = load_settings()
    # 検証
    assert result.xdg_config_home == "/tmp/c"
    assert result.xdg_state_home == "/tmp/s"
    assert result.prompts_dir == "/tmp/p"


def test_load_settings_when_lowercase_file_keys_in_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """小文字の端末の設定のキーと同じ名前の環境変数を参照しない（正常系）。"""
    # 準備
    monkeypatch.setenv("port", "9300")
    monkeypatch.setenv("state_dir", "/tmp/x")
    monkeypatch.setenv("log_level", "ERROR")
    # 実行
    result = load_settings({"port": 9002})
    # 検証
    assert result.port == 9002
    assert result.state_dir is None
    assert result.log_level == "INFO"


def test_load_settings_when_empty_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    """空の環境変数は未設定として端末の設定の値を使う（正常系）。"""
    # 準備
    _set_env(
        monkeypatch,
        {"PROJECT_INDEX_PORT": "", "PROJECT_INDEX_STATE_DIR": "", "PROJECT_INDEX_LOG_LEVEL": ""},
    )
    # 実行
    result = load_settings({"port": 9002, "state_dir": "/tmp/a", "log_level": "ERROR"})
    # 検証
    assert result.port == 9002
    assert result.resolved_state_dir == Path("/tmp/a")
    assert result.log_level == "ERROR"


@pytest.mark.parametrize("raw", ["abc", "0", "70000"])
def test_load_settings_when_port_env_invalid(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    """ポートの環境変数の違反（異常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", raw)
    # 実行・検証
    with pytest.raises(SettingsEnvInvalidError) as exc_info:
        load_settings()
    assert exc_info.value.violations[0].rule == (
        f"PROJECT_INDEX_PORT: 1〜65535 の整数にしてください（{raw}）"
    )


def test_load_settings_when_log_level_env_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """ログのレベルの環境変数の違反（異常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "VERBOSE")
    # 実行・検証
    with pytest.raises(SettingsEnvInvalidError) as exc_info:
        load_settings()
    assert exc_info.value.violations[0].path == "PROJECT_INDEX_LOG_LEVEL"


def test_load_settings_when_log_level_env_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """ログのレベルの違反の本文（異常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "VERBOSE")
    # 実行・検証
    with pytest.raises(SettingsEnvInvalidError) as exc_info:
        load_settings()
    assert exc_info.value.violations[0].rule == (
        "PROJECT_INDEX_LOG_LEVEL: DEBUG・INFO・WARNING・ERROR・CRITICAL のどれかにしてください（VERBOSE）"
    )


def test_load_settings_when_two_envs_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """2 つの環境変数の違反を全て持つ（異常系）。"""
    # 準備
    monkeypatch.setenv("PROJECT_INDEX_PORT", "abc")
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "VERBOSE")
    # 実行・検証
    with pytest.raises(SettingsEnvInvalidError) as exc_info:
        load_settings()
    assert sorted(violation.rule for violation in exc_info.value.violations) == [
        "PROJECT_INDEX_LOG_LEVEL: DEBUG・INFO・WARNING・ERROR・CRITICAL のどれかにしてください（VERBOSE）",
        "PROJECT_INDEX_PORT: 1〜65535 の整数にしてください（abc）",
    ]
