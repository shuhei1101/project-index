"""`write_docs` のスキーマの違反に、違反した項目のスキーマの説明を添える。"""

from __future__ import annotations

import ast
from contextlib import suppress
from typing import TYPE_CHECKING, cast

from jsonschema import FormatChecker
from jsonschema.validators import Draft202012Validator, validator_for
from referencing.exceptions import Unresolvable

from project_index.features.validation.rules import REQUIRED_MESSAGE, ROOT_PATH
from project_index.features.write.types import WriteViolation
from project_index.shared.narrowing import is_dict
from project_index.shared.schema_check import (
    SchemaValidator,
    format_path,
    iter_validation_errors,
)

if TYPE_CHECKING:
    from jsonschema.exceptions import ValidationError

    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlMapping

HINT_KEYS = ("title", "description", "x-rules", "examples", "x-bad-examples")


def _definition(error: ValidationError) -> object:
    """違反に添える定義を返す（`required` は無かったキーの定義、それ以外は違反した値に当てた定義）。"""
    if error.validator != "required":
        return error.schema
    matched = REQUIRED_MESSAGE.match(error.message)
    if matched is None:
        return None
    try:
        missing = str(ast.literal_eval(matched.group(1)))
    except ValueError, SyntaxError:
        return None
    schema: object = error.schema
    properties = schema.get("properties") if is_dict(schema) else None
    return properties.get(missing) if is_dict(properties) else None


def _hint(definition: object) -> dict[str, object] | None:
    """定義から `HINT_KEYS` のうち持つキーだけを取り出す（1 つも無ければ `None`）。"""
    if not is_dict(definition):
        return None
    hint = {str(key): definition[key] for key in HINT_KEYS if key in definition}
    return hint or None


def attach_schema_hints(
    violations: list[Violation], *, schema: YamlMapping, data: YamlMapping
) -> list[WriteViolation]:
    """文書の検査の違反のうちスキーマの違反に、違反した項目のスキーマの説明を添える。"""
    hints: dict[tuple[str, str], dict[str, object]] = {}
    # スキーマの検査と同じ検査器で違反を引き直し、`path`・`rule` の組で説明を記録する
    if schema:
        validator_class = validator_for(dict(schema), default=Draft202012Validator)
        validator = validator_class(dict(schema), format_checker=FormatChecker())
        # 解決できない `$ref` の違反は説明を持たないので、それまでに記録した説明だけで続ける
        with suppress(Unresolvable):
            for error in iter_validation_errors(cast("SchemaValidator", validator), data):
                hint = _hint(_definition(error))
                if hint is not None:
                    path = format_path(error.absolute_path) or ROOT_PATH
                    hints.setdefault((path, error.message), hint)
    return [
        WriteViolation(
            path=violation.path,
            rule=violation.rule,
            fix=violation.fix,
            index=violation.index,
            doc=violation.doc,
            schema=hints.get((violation.path, violation.rule)),
        )
        for violation in violations
    ]
