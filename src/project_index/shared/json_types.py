"""YAML・JSON から読み込んだ値の型。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]
type YamlValue = (
    str | int | float | bool | date | datetime | list[YamlValue] | dict[str, YamlValue] | None
)
type YamlObject = dict[str, YamlValue]
type YamlMapping = Mapping[str, YamlValue]
