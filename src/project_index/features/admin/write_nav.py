"""管理の MCP の `write_nav` の中身。"""

import json
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.access.types import Target
from project_index.features.admin.candidate import (
    CONFIG_FILE,
    find_config_file,
    resolve_path_argument,
)
from project_index.features.admin.nav_operations import apply_nav_operation
from project_index.features.admin.types import (
    WriteNavRequest,
    WriteNavResult,
)
from project_index.features.read.nav import (
    check_nav_filters,
    nav_auto_counts,
    nav_fields,
    zero_count_warnings,
)
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.assemble import assemble_source
from project_index.features.sources.schema_ref import terminal_lookup
from project_index.shared.errors import (
    ConfigNotFoundError,
    ConfigParseError,
    InvalidArgumentError,
    NavInvalidError,
    Violation,
)
from project_index.shared.files import replace_file
from project_index.shared.paths import normalize_path
from project_index.shared.yaml_io import YamlLoadError, dump_roundtrip, load_roundtrip, load_yaml

if TYPE_CHECKING:
    from project_index.features.documents.types import Document
    from project_index.features.search.fields import FieldType
    from project_index.features.sources.types import ServedSource
    from project_index.server.deps import Handlers
    from project_index.shared.json_types import YamlObject

__all__ = ["write_nav"]


def _overlaid_nav(handlers: Handlers, config_file: Path) -> Path | None:
    """`config` の先頭が同じ `project-index.yaml` の行で、`nav` を持つ 2 つ目以降のファイルを返す。"""
    for entry in handlers.terminal.sources:
        if normalize_path(entry.config[0]) != config_file:
            continue
        for extra in entry.config[1:]:
            path = normalize_path(extra)
            try:
                value = load_yaml(path.read_text(encoding="utf-8"), file=str(path))
            except OSError, UnicodeDecodeError, YamlLoadError:
                continue
            if isinstance(value, dict) and "nav" in value:
                return path
    return None


def _nav_documents(
    handlers: Handlers, source: ServedSource
) -> tuple[list[Document], dict[str, FieldType], dict[str, dict[str, str]]]:
    """配信元の文書と、nav の条件の使える項目と、行の ID → `metadata` を返す。"""
    target = Target(source, source.root, None, None, "read")
    documents = handlers.store.load(target).documents
    fields, columns = nav_fields(handlers.store, target, source)
    return documents, fields, columns


def write_nav(request: WriteNavRequest, *, handlers: Handlers) -> WriteNavResult:
    """`project-index.yaml` の `nav` のタブと group を名前で指して追加・修正・削除する。"""
    target = resolve_path_argument(request.path)
    root = target.parent if target.suffix == ".yaml" else target
    config_file = find_config_file(root)
    if not config_file.is_file():
        raise ConfigNotFoundError(
            message=f"配信元の設定がありません: {config_file}",
            path=str(config_file),
            next_steps=["/project-index:setup で配信元を追加してください"],
        )
    try:
        original = config_file.read_text(encoding="utf-8")
        doc = load_roundtrip(original, file=str(config_file))
    except YamlLoadError as error:
        raise ConfigParseError(
            message=f"配信元の設定を読み込めません: {config_file}（{error}）",
            line=error.line,
            column=error.column,
        ) from error
    overlaid = _overlaid_nav(handlers, config_file)
    if overlaid is not None:
        raise InvalidArgumentError(
            message="引数が正しくありません: 1 件",
            violations=[
                Violation(
                    path="path",
                    rule=(
                        f"重ねた設定のファイル {overlaid} が nav を持つため、"
                        "配信に出るのはそちらの nav です"
                    ),
                    fix="重ねた設定のファイルの nav を削除してください",
                )
            ],
        )
    current = doc.get("nav")
    nav: YamlObject = (
        json.loads(json.dumps(current)) if isinstance(current, Mapping) else {"tabs": []}
    )
    for index, operation in enumerate(request.operations):
        apply_nav_operation(nav, operation, index)
    doc["nav"] = nav
    # 読んだ設定のファイルの配列の字下げで書く
    text = dump_roundtrip(doc, original=original)
    # 書いた後の設定を使い捨てのフォルダに置き、配信元を組み立てて確かめる
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory) / CONFIG_FILE
        file.write_text(text, encoding="utf-8")
        source, _, violations = assemble_source(
            [file],
            source_id=None,
            scope_read=[],
            scope_write=None,
            root_override=root,
            lookup=terminal_lookup(handlers.terminal),
            exclusion_check=search_exclude_violations,
        )
    nav_violations = [
        item for item in violations if item.path == "nav" or item.path.startswith("nav.")
    ]
    documents: list[Document] = []
    fields: dict[str, FieldType] = {}
    columns: dict[str, dict[str, str]] = {}
    if source is not None:
        documents, fields, columns = _nav_documents(handlers, source)
        nav_violations.extend(
            check_nav_filters(
                nav,
                table_ids=[row.id for row in source.config.documents if row.enabled],
                fields=fields,
            )
        )
    if nav_violations:
        raise NavInvalidError(
            message=f"画面の構成が正しくありません: {len(nav_violations)} 件",
            violations=nav_violations,
        )
    replace_file(config_file, text)
    counts = nav_auto_counts(
        nav,
        documents,
        fields=fields,
        today=datetime.now(UTC).astimezone().date(),
        columns=columns,
    )
    return WriteNavResult(
        path=str(config_file),
        nav=dump_roundtrip(CommentedMap(nav)),
        counts=counts,
        warnings=zero_count_warnings(counts),
    )
