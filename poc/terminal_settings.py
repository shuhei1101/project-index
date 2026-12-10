"""PoC: pydantic-settings で環境変数と端末の設定を今の優先順位で読み込む。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from project_index.features.settings.query import (
    read_settings_file,
    unknown_top_level_keys,
    validate_terminal_config,
)
from project_index.features.settings.types import TerminalConfigInvalidError
from project_index.shared.errors import Violation
from project_index.shared.narrowing import is_dict
from project_index.shared.paths import normalize_path
from project_index.shared.yaml_io import load_yaml

PORT_ENV = "PROJECT_INDEX_PORT"
PORT_MIN = 1
PORT_MAX = 65535


def _xdg(value: str | None, default: str) -> Path:
    """XDG の値を、空か相対パスなら既定に替えて返す。"""
    raw = value or ""
    return normalize_path(raw if os.path.isabs(raw) else default)


class TerminalSettings(BaseSettings):
    """環境変数と端末の設定の本文を、環境変数 → 本文 → 既定の順で重ねる。"""

    # 環境変数名は大文字だけで照合し、YAML のキー（小文字）と取り違えない
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=True)

    config: str | None = Field(default=None, validation_alias="PROJECT_INDEX_CONFIG")
    xdg_config_home: str | None = Field(default=None, validation_alias="XDG_CONFIG_HOME")
    xdg_state_home: str | None = Field(default=None, validation_alias="XDG_STATE_HOME")
    prompts_dir: str | None = Field(default=None, validation_alias="PROJECT_INDEX_PROMPTS_DIR")
    port: int = Field(default=8786, validation_alias=AliasChoices(PORT_ENV, "port"))
    state_dir: str | None = Field(
        default=None, validation_alias=AliasChoices("PROJECT_INDEX_STATE_DIR", "state_dir")
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", validation_alias=AliasChoices("PROJECT_INDEX_LOG_LEVEL", "log_level")
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """環境変数を本文（init に渡す辞書）より先に有効にする。"""
        return (env_settings, init_settings)

    @field_validator("port", mode="before")
    @classmethod
    def _check_port(cls, value: object) -> object:
        """環境変数の文字列を今の `listen_port` と同じ規則で確かめる。"""
        # 文字列で届くのは環境変数だけ（本文の port はスキーマで整数に限っている）
        if isinstance(value, str) and not (
            value.isdecimal() and PORT_MIN <= int(value) <= PORT_MAX
        ):
            raise ValueError(f"{PORT_ENV}: 1〜65535 の整数にしてください（{value}）")
        return value

    @property
    def config_file(self) -> Path:
        """端末の設定のパス。"""
        if self.config:
            return normalize_path(self.config)
        return _xdg(self.xdg_config_home, "~/.config") / "project-index/settings.yaml"

    @property
    def resolved_state_dir(self) -> Path:
        """状態の置き場。"""
        if self.state_dir:
            return normalize_path(self.state_dir)
        return _xdg(self.xdg_state_home, "~/.local/state") / "project-index"


def _build(path: Path | None, data: dict[str, object]) -> TerminalSettings:
    """Settings を作り、環境変数の違反を今と同じ `TerminalConfigInvalidError` にする。"""
    try:
        return TerminalSettings(**data)
    except ValidationError as error:
        # 本文はスキーマを通っているので、ここに来るのは環境変数の違反
        first = error.errors()[0]
        message = str(first.get("ctx", {}).get("error", first["msg"]))
        raise TerminalConfigInvalidError(
            file=path, message=message, violations=[Violation(path=PORT_ENV, rule=message)]
        ) from error


def location() -> TerminalSettings:
    """1 段目: 環境変数だけで場所を決める。"""
    return _build(None, {})


def load(text: str | None = None) -> tuple[TerminalSettings, list[str], dict[object, object]]:
    """2 段目: 本文を 1 回だけ参照して検証し、検証した本文で Settings を作る。"""
    path = location().config_file
    # 本文を指定されていなければファイルから 1 回だけ参照する
    if text is None:
        if not path.is_file():
            raise TerminalConfigInvalidError(file=path, message=f"{path}: 端末の設定が見つかりません")
        text, _version = read_settings_file(path)
    value = load_yaml(text, file=str(path))
    violations = validate_terminal_config(value if value is not None else {})
    # スキーマの違反があれば今と同じメッセージで止める
    if violations:
        raise TerminalConfigInvalidError(
            file=path,
            message=f"{path}: 端末の設定に違反が {len(violations)} 件あります",
            violations=violations,
        )
    data: dict[object, object] = value if is_dict(value) else {}
    settings = _build(path, {str(k): v for k, v in data.items()})
    return settings, unknown_top_level_keys(data), data
