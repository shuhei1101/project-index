"""端末の設定の読み込み。"""

from __future__ import annotations

import math
from importlib import resources
from typing import TYPE_CHECKING, cast

from project_index.features.settings.types import (
    SettingsWarning,
    SourceEntry,
    TerminalConfig,
    TerminalConfigInvalidError,
)
from project_index.shared.errors import Violation
from project_index.shared.hashing import content_hash
from project_index.shared.logger import get_logger
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.paths import normalize_path
from project_index.shared.schema_check import schema_violations
from project_index.shared.settings import SettingsEnvInvalidError, load_settings
from project_index.shared.timeouts import Timeouts
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from project_index.shared.json_types import YamlObject
    from project_index.shared.settings import Settings
    from project_index.shared.timeouts import TimeoutName

SETTINGS_SCHEMA = "schemas/settings.schema.yaml"
SETTINGS_VERSION = "2"
UNKNOWN_KEY_REASON = "project-index が知らないキーです。値は使用せず、ファイルに残します"

# 応答の上限を、書き込みの期限と読み込みの待ちの何倍以上にするか
_RESPONSE_FACTOR = 1.5
# 読み込みの待ちの後に、書き込みの期限までに残す秒数
_SOURCE_LOAD_MARGIN_SEC = 10
# 書き込みの API の書き込みの期限の後に、生成・コミット・プッシュ・照合と応答の組み立てに残す秒数
_WRITE_API_MARGIN_SEC = 16

logger = get_logger(__name__)


def _settings_schema() -> YamlObject:
    """配布に同梱した端末の設定のスキーマを読む。"""
    text = resources.files("project_index").joinpath(SETTINGS_SCHEMA).read_text(encoding="utf-8")
    # 同梱したスキーマの最上位は、キーが文字列の辞書
    return cast("YamlObject", load_yaml(text))


def validate_terminal_config(value: object) -> list[Violation]:
    """端末の設定の値をスキーマと行の間の決まりで確かめ、違反を全て返す。"""
    violations = schema_violations(_settings_schema(), value)
    if not is_dict(value):
        return violations
    sources = value.get("sources")
    if is_list(sources):
        violations.extend(_duplicate_ids(sources))
        violations.extend(_empty_globs(sources))
    # スキーマの違反がある上限は、組み合わせを確認しない
    timeouts = value.get("timeouts", {})
    if not any(item.path.split(".")[0] == "timeouts" for item in violations):
        violations.extend(_timeout_violations(Timeouts.model_validate(timeouts)))
    # 参照できるバージョンより新しい設定
    version = value.get("version")
    if isinstance(version, str) and version.isdigit() and int(version) > int(SETTINGS_VERSION):
        violations.append(Violation(path="version", rule="このサーバーより新しい設定です"))
    return violations


def _duplicate_ids(sources: list[object]) -> list[Violation]:
    """行の ID が先の行と重なる違反を集める（id を省いた行は配信元の読み込みで比べる）。"""
    violations: list[Violation] = []
    seen: set[str] = set()
    for index, row in enumerate(sources):
        row_id = row.get("id") if is_dict(row) else None
        if not isinstance(row_id, str):
            continue
        if row_id in seen:
            violations.append(
                Violation(
                    path=f"sources[{index}].id",
                    rule=f"{row_id} は既に使用されています",
                    fix="別の ID にしてください",
                )
            )
        seen.add(row_id)
    return violations


def _empty_globs(sources: list[object]) -> list[Violation]:
    """作業場所の glob にある空の文字列の違反を集める。"""
    violations: list[Violation] = []
    for index, row in enumerate(sources):
        scope = row.get("scope") if is_dict(row) else None
        if not is_dict(scope):
            continue
        for key in ("read", "write"):
            globs = scope.get(key)
            if not is_list(globs):
                continue
            violations.extend(
                Violation(
                    path=f"sources[{index}].scope.{key}[{position}]",
                    rule="空の文字列は記載できません",
                )
                for position, glob in enumerate(globs)
                if glob == ""
            )
    return violations


def _timeout_violations(timeouts: Timeouts) -> list[Violation]:
    """ほかのキーを使用した範囲を満たさない待ちの上限の違反を集める。"""
    docs_max = timeouts.docs_mcp_response_sec / _RESPONSE_FACTOR
    # 確認するキー → （相手のキー, 相手の値から求めた最大）
    limits: dict[TimeoutName, tuple[TimeoutName, float]] = {
        "docs_mcp_write_deadline_sec": ("docs_mcp_response_sec", docs_max),
        "source_load_sec": ("docs_mcp_response_sec", docs_max - _SOURCE_LOAD_MARGIN_SEC),
        "write_api_write_deadline_sec": (
            "write_api_response_sec",
            timeouts.write_api_response_sec - _WRITE_API_MARGIN_SEC,
        ),
    }
    values = timeouts.model_dump()
    return [
        Violation(
            path=f"timeouts.{name}",
            rule=(
                f"{values[name]} 秒は、timeouts.{other}（{values[other]} 秒）から求めた上限の "
                f"{math.floor(maximum)} 秒を超えています"
            ),
            fix="どちらかのキーの値を変更してください",
        )
        for name, (other, maximum) in limits.items()
        if values[name] > maximum
    ]


def read_settings_file(path: Path) -> tuple[str, str]:
    """`settings.yaml` を 1 回だけ読み、本文と内容のバージョンを返す。"""
    raw = path.read_bytes()
    return raw.decode("utf-8"), content_hash(raw)


def unknown_top_level_keys(value: Iterable[object]) -> list[str]:
    """端末の設定の値の最上位の、スキーマの `properties` に無いキーをファイルの順に返す。"""
    properties = _settings_schema().get("properties")
    known = set(properties) if isinstance(properties, dict) else set[str]()
    return [str(key) for key in value if key not in known]


def unknown_key_warnings(config: TerminalConfig) -> list[SettingsWarning]:
    """端末の設定の知らないキーを、端末の設定の API の警告の並びにする。"""
    return [SettingsWarning(path=key, reason=UNKNOWN_KEY_REASON) for key in config.unknown_keys]


def log_unknown_keys(config: TerminalConfig) -> None:
    """端末の設定の知らないキーを警告のログに書く。"""
    if config.unknown_keys:
        logger.warning(
            "端末の設定に project-index が知らないキーがある（%s・%s）",
            config.file,
            ", ".join(config.unknown_keys),
        )


def load_terminal_config(
    path: Path, *, settings: Settings, text: str | None = None
) -> TerminalConfig:
    """`settings.yaml` を読み、スキーマの違反を全て集めてから端末の設定にする。"""
    # 本文を渡されたときはファイルを読まない（内容のバージョンと同じ本文から作る）
    if text is None:
        if not path.is_file():
            raise TerminalConfigInvalidError(
                file=path, message=f"{path}: 端末の設定が見つかりません"
            )
        text = path.read_text(encoding="utf-8")
    try:
        value = load_yaml(text, file=str(path))
    except YamlLoadError as error:
        location = f"{error.line}:{error.column}: " if error.line else ""
        raise TerminalConfigInvalidError(
            file=path,
            message=str(error),
            violations=[Violation(path="$", rule=f"{location}{error.reason}")],
        ) from error
    violations = validate_terminal_config(value if value is not None else {})
    if violations:
        raise TerminalConfigInvalidError(
            file=path,
            message=f"{path}: 端末の設定に違反が {len(violations)} 件あります",
            violations=violations,
        )
    # スキーマを通った設定は辞書（空のファイルは空の辞書として扱う）
    data: dict[object, object] = value if is_dict(value) else {}
    # 環境変数 → 本文 → 既定の順に重ねる（環境変数の違反は端末の設定の違反として送る）
    try:
        layered = load_settings({str(key): item for key, item in data.items()})
    except SettingsEnvInvalidError as error:
        raise TerminalConfigInvalidError(
            file=path, message=error.message, violations=error.violations
        ) from error
    state_dir = layered.resolved_state_dir
    log_value = data.get("log_dir")
    log_dir = normalize_path(str(log_value)) if "log_dir" in data else state_dir / "logs"
    values = {
        key: data[key]
        for key in (
            "port",
            "bind",
            "seen_retention_days",
            "snapshot_max_gb",
            "snapshot_retention_days",
            "snapshot_keep",
            "cache_max_gb",
            "parse_store_max_gb",
            "timeouts",
            "mdmark_ref",
        )
        if key in data
    }
    return TerminalConfig.model_validate(
        {
            "file": path,
            "unknown_keys": unknown_top_level_keys(data),
            "version": data["version"],
            "clone": normalize_path(str(data["clone"])),
            "state_dir": state_dir,
            "log_dir": log_dir,
            "listen_port": layered.port,
            "log_level": layered.log_level,
            "sources": [SourceEntry.model_validate(row) for row in _rows(data.get("sources"))],
            **values,
        }
    )


def _rows(value: object) -> list[object]:
    """`sources` の値を行の並びにする（無ければ空）。"""
    return value if is_list(value) else []
