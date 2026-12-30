"""環境変数と端末の設定の値を、環境変数 → 端末の設定の本文 → 既定の順に重ねる Settings。"""

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Literal, override

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from project_index.shared.errors import ProjectIndexError, Violation
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pydantic_core import ErrorDetails

PORT_ENV = "PROJECT_INDEX_PORT"
CONFIG_ENV = "PROJECT_INDEX_CONFIG"
XDG_CONFIG_HOME_ENV = "XDG_CONFIG_HOME"
DEFAULT_CONFIG_HOME = "~/.config"
DEFAULT_STATE_HOME = "~/.local/state"
CONFIG_FILE = "project-index/settings.yaml"
STATE_SUBDIR = "project-index"
# 環境変数で上書きできる端末の設定のキーと、その環境変数の名前
FILE_KEY_ENV: Mapping[str, str] = {
    "port": PORT_ENV,
    "state_dir": "PROJECT_INDEX_STATE_DIR",
    "log_level": "PROJECT_INDEX_LOG_LEVEL",
}
PORT_MIN = 1
PORT_MAX = 65535

type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _xdg_base(value: str | None, default: str) -> Path:
    """XDG の値を、空か相対パスなら既定に替えて正規化する（相対パスは仕様で無効）。"""
    raw = value or ""
    return normalize_path(raw if os.path.isabs(raw) else default)


class Settings(BaseSettings):
    """環境変数 → 端末の設定の本文 → 既定の順に重ねた、環境変数で上書きできる設定の値。"""

    # 環境変数名は validation_alias の 1 つだけと大文字小文字を区別して照合し、空の値は未設定として扱う
    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        extra="ignore", case_sensitive=True, frozen=True, env_ignore_empty=True
    )

    config: str | None = Field(default=None, validation_alias=CONFIG_ENV)
    xdg_config_home: str | None = Field(default=None, validation_alias=XDG_CONFIG_HOME_ENV)
    xdg_state_home: str | None = Field(default=None, validation_alias="XDG_STATE_HOME")
    prompts_dir: str | None = Field(default=None, validation_alias="PROJECT_INDEX_PROMPTS_DIR")
    # 環境変数で上書きできるキーの既定値は、ここのみに持つ（端末の設定のみのキーの既定値は `TerminalConfig` が持つ）
    port: int = Field(default=8786, validation_alias=PORT_ENV)
    state_dir: str | None = Field(default=None, validation_alias=FILE_KEY_ENV["state_dir"])
    log_level: LogLevel = Field(default="INFO", validation_alias=FILE_KEY_ENV["log_level"])

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """環境変数を、init の引数（端末の設定の本文）より先に有効にする。"""
        return (env_settings, init_settings)

    @field_validator("port", mode="before")
    @classmethod
    def _check_port(cls, value: object) -> object:
        """文字列の値（環境変数）を 1〜65535 の整数かで確かめる。"""
        # 文字列で届くのは環境変数だけ（本文の port はスキーマで整数に限っている）
        if isinstance(value, str) and not (
            value.isdecimal() and PORT_MIN <= int(value) <= PORT_MAX
        ):
            message = f"{PORT_ENV}: 1〜65535 の整数にしてください（{value}）"
            raise ValueError(message)
        return value

    @property
    def config_file(self) -> Path:
        """端末の設定のパス。"""
        if self.config:
            return normalize_path(self.config)
        return _xdg_base(self.xdg_config_home, DEFAULT_CONFIG_HOME) / CONFIG_FILE

    @property
    def resolved_state_dir(self) -> Path:
        """状態の置き場（環境変数が端末の設定の `state_dir` より優先）。"""
        if self.state_dir:
            return normalize_path(self.state_dir)
        return _xdg_base(self.xdg_state_home, DEFAULT_STATE_HOME) / STATE_SUBDIR


@dataclass(kw_only=True)
class SettingsEnvInvalidError(ProjectIndexError):
    """環境変数の値が Settings の検証に通らないことを、環境変数ごとの本文で表す。"""

    violations: list[Violation] = field(default_factory=list[Violation])


def _rule(error: ErrorDetails) -> str:
    """pydantic のエラー 1 件を、環境変数の名前で始まる日本語の本文にする。"""
    name = str(error["loc"][0]) if error["loc"] else ""
    context = error.get("ctx", {})
    # field_validator が送った本文はそのまま使う
    if error["type"] == "value_error":
        return str(context.get("error", error["msg"]))
    # 許可する値の一覧に無い
    if error["type"] == "literal_error":
        allowed = "・".join(LogLevel.__value__.__args__)
        return f"{name}: {allowed} のどれかにしてください（{error['input']}）"
    return f"{name}: {error['msg']}"


def load_settings(file_values: Mapping[str, object] | None = None) -> Settings:
    """環境変数と、スキーマを通した端末の設定の本文の辞書から Settings を作る。"""
    # 本文のキーを環境変数の名前へ読み替える（対応に無いキーは渡さない）
    values = {
        env: file_values[key]
        for key, env in FILE_KEY_ENV.items()
        if file_values is not None and key in file_values
    }
    try:
        # キーは環境変数の名前（validation_alias）で、値は端末の設定のスキーマで検証済み
        return Settings(**values)  # pyright: ignore[reportArgumentType]
    except ValidationError as error:
        violations = [
            Violation(path=str(item["loc"][0]) if item["loc"] else "", rule=_rule(item))
            for item in error.errors()
        ]
        raise SettingsEnvInvalidError(message=violations[0].rule, violations=violations) from error
