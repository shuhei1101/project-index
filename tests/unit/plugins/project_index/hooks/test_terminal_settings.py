from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.shared.timeouts import Timeouts
from tests.conftest import dig, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType


def test_config_path(load_hook: Callable[[str], ModuleType]) -> None:
    """PROJECT_INDEX_CONFIG が優先（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    env = {"PROJECT_INDEX_CONFIG": "/tmp/x/settings.yaml", "XDG_CONFIG_HOME": "/tmp/c"}
    # 実行
    result = hook.config_path(env)
    # 検証
    assert result == Path("/tmp/x/settings.yaml")


def test_config_path_when_xdg_config_home_set(load_hook: Callable[[str], ModuleType]) -> None:
    """XDG_CONFIG_HOME の下（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    env = {"XDG_CONFIG_HOME": "/tmp/c"}
    # 実行
    result = hook.config_path(env)
    # 検証
    assert result == Path("/tmp/c/project-index/settings.yaml")


@pytest.mark.parametrize("env", [{}, {"XDG_CONFIG_HOME": ""}, {"XDG_CONFIG_HOME": "rel"}])
def test_config_path_when_unset_or_relative(
    load_hook: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
) -> None:
    """未設定・空の文字列・相対パスは既定（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    monkeypatch.setenv("HOME", "/home/u")
    # 実行
    result = hook.config_path(env)
    # 検証
    assert result == Path("/home/u/.config/project-index/settings.yaml")


def test_top_level_value(load_hook: Callable[[str], ModuleType], tmp_path: Path) -> None:
    """引用符とコメントを除く（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text(
        'version: "1"\nclone: "~/project-index"  # クローン\nsources:\n  - id: a\n    clone: /other\n',
        encoding="utf-8",
    )
    # 実行
    result = hook.top_level_value(config, "clone")
    # 検証
    assert result == "~/project-index"


def test_top_level_value_when_missing(
    load_hook: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """行かファイルが無い（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    no_line = tmp_path / "no_line.yaml"
    no_line.write_text('version: "1"\nclone: /clone\n', encoding="utf-8")
    # 実行
    result_no_line = hook.top_level_value(no_line, "port")
    result_no_file = hook.top_level_value(tmp_path / "missing.yaml", "port")
    # 検証
    assert result_no_line is None
    assert result_no_file is None


def test_connect_port_when_env_set(load_hook: Callable[[str], ModuleType], tmp_path: Path) -> None:
    """環境変数が優先（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text('version: "1"\nport: 9002\n', encoding="utf-8")
    env = {"PROJECT_INDEX_PORT": "9001", "PROJECT_INDEX_CONFIG": str(config)}
    # 実行
    result = hook.connect_port(env)
    # 検証
    assert result == 9001


def test_connect_port_when_terminal_config(
    load_hook: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """端末の設定の port（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text('version: "1"\nport: 9002\n', encoding="utf-8")
    env = {"PROJECT_INDEX_CONFIG": str(config)}
    # 実行
    result = hook.connect_port(env)
    # 検証
    assert result == 9002


def test_connect_port_when_not_integer(
    load_hook: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """整数として解釈できない値は無いものとして扱う（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text('version: "1"\nport: x\n', encoding="utf-8")
    env_invalid = {"PROJECT_INDEX_PORT": "abc", "PROJECT_INDEX_CONFIG": str(config)}
    env_missing = {
        "PROJECT_INDEX_PORT": "abc",
        "PROJECT_INDEX_CONFIG": str(tmp_path / "missing.yaml"),
    }
    # 実行
    result_invalid = hook.connect_port(env_invalid)
    result_missing = hook.connect_port(env_missing)
    # 検証
    assert result_invalid == 8786
    assert result_missing == 8786


def _server_config_file(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> Path:
    """環境変数を入れ替えてサーバーの設定を作り、端末の設定の場所を返す。"""
    from project_index.shared.settings import load_settings

    for name in ("PROJECT_INDEX_CONFIG", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return load_settings().config_file


def test_config_path_when_server_rules(
    load_hook: Callable[[str], ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    """サーバーの規則と一致する（正常系）。"""
    from project_index.shared import settings as server
    from project_index.shared.settings import Settings

    # 準備
    hook = load_hook("terminal_settings")
    monkeypatch.setenv("HOME", "/home/u")
    envs = [
        {},
        {"XDG_CONFIG_HOME": "/tmp/c"},
        {"PROJECT_INDEX_CONFIG": "/tmp/x/settings.yaml", "XDG_CONFIG_HOME": "/tmp/c"},
    ]
    # 実行
    hook_paths = [hook.config_path(env) for env in envs]
    server_paths = [_server_config_file(monkeypatch, env) for env in envs]
    # 検証
    assert hook_paths == server_paths
    assert (
        hook.PORT_ENV,
        hook.CONFIG_ENV,
        hook.XDG_CONFIG_HOME_ENV,
        hook.DEFAULT_CONFIG_HOME,
        hook.CONFIG_FILE,
    ) == (
        server.PORT_ENV,
        server.CONFIG_ENV,
        server.XDG_CONFIG_HOME_ENV,
        server.DEFAULT_CONFIG_HOME,
        server.CONFIG_FILE,
    )
    assert Settings.model_fields["port"].default == hook.DEFAULT_PORT


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "timeouts:\n  # 待ち\n  hook_connect_sec: 3\n  hook_request_sec: 5  # 秒\nport: 1\n",
            id="block",
        ),
        pytest.param("timeouts: {hook_connect_sec: 3, hook_request_sec: 5}\n", id="flow"),
    ],
)
def test_nested_value(load_hook: Callable[[str], ModuleType], tmp_path: Path, text: str) -> None:
    """2 つの記載方法のどちらからも取得する（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text(text, encoding="utf-8")
    # 実行
    result = hook.nested_value(config, "timeouts", "hook_request_sec")
    # 検証
    assert result == "5"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        pytest.param("settings.yaml", "version: '2'\n", id="no_parent"),
        pytest.param(
            "settings.yaml", "timeouts:\nother:\n  hook_request_sec: 5\n", id="other_parent"
        ),
        pytest.param("missing.yaml", "timeouts: {hook_request_sec: 5}\n", id="no_file"),
    ],
)
def test_nested_value_when_missing(
    load_hook: Callable[[str], ModuleType], tmp_path: Path, name: str, text: str
) -> None:
    """該当する行が無い（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    (tmp_path / "settings.yaml").write_text(text, encoding="utf-8")
    # 実行
    result = hook.nested_value(tmp_path / name, "timeouts", "hook_request_sec")
    # 検証
    assert result is None


def test_hook_timeout(load_hook: Callable[[str], ModuleType], tmp_path: Path) -> None:
    """端末の設定の値を優先する（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text("timeouts: {hook_request_sec: 5}\n", encoding="utf-8")
    env = {"PROJECT_INDEX_CONFIG": str(config)}
    # 実行
    request_sec = hook.hook_timeout(env, "hook_request_sec")
    connect_sec = hook.hook_timeout(env, "hook_connect_sec")
    # 検証
    assert request_sec == 5
    assert connect_sec == 3


@pytest.mark.parametrize("value", ["x", "0", "21"])
def test_hook_timeout_when_invalid(
    load_hook: Callable[[str], ModuleType], tmp_path: Path, value: str
) -> None:
    """解釈できない値と範囲外の値は既定値（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    config = tmp_path / "settings.yaml"
    config.write_text(f"timeouts:\n  hook_request_sec: {value}\n", encoding="utf-8")
    # 実行
    result = hook.hook_timeout({"PROJECT_INDEX_CONFIG": str(config)}, "hook_request_sec")
    # 検証
    assert result == 10


def test_hook_timeout_when_server_rules(load_hook: Callable[[str], ModuleType]) -> None:
    """既定値と最大がサーバーと一致する（正常系）。"""
    # 準備
    hook = load_hook("terminal_settings")
    schema = load_yaml(
        (resources.files("project_index") / "schemas" / "settings.schema.yaml").read_text(
            encoding="utf-8"
        )
    )
    defaults = Timeouts().model_dump()
    # 実行
    result = hook.HOOK_TIMEOUTS
    # 検証
    assert result == {
        key: (
            defaults[key],
            dig(schema, "properties", "timeouts", "properties", key, "maximum"),
        )
        for key in ("hook_connect_sec", "hook_request_sec")
    }
