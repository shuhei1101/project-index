"""管理の MCP の try_convert の中身。"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.access.types import Target
from project_index.features.admin.candidate import load_candidate
from project_index.features.admin.types import (
    TryConvertRequest,
    TryConvertResult,
)
from project_index.features.convert.service import ConvertService
from project_index.features.sources.schema_ref import terminal_lookup
from project_index.shared.errors import (
    ConverterNotDefinedError,
    ConvertScriptError,
    DocumentNotFoundError,
    ValidationFailedError,
)
from project_index.shared.paths import normalize_path

if TYPE_CHECKING:
    from project_index.features.convert.types import Converted
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import DocumentTable
    from project_index.server.deps import Handlers


DOCUMENT_SEPARATOR = "\n\n---\n\n"


def _body_file_table(handlers: Handlers, target: Target, relative: str) -> DocumentTable | None:
    """本文のファイルが `relative` の文書を持つ、最初の有効な文書の行を返す。"""
    return next(
        (
            row
            for row in target.source.config.documents
            if row.enabled
            and row.body_file is not None
            and any(
                document.body_path == relative
                for document in handlers.store.load(target, kinds=[row.id]).documents
            )
        ),
        None,
    )


def _convert_once(handlers: Handlers, target: Target, documents: list[Document]) -> list[Converted]:
    """配信中の変換のキャッシュを汚さないよう、使い捨てのフォルダをキャッシュのフォルダにして変換する。"""
    with tempfile.TemporaryDirectory() as directory:
        converter = ConvertService(
            Path(directory), handlers.store, handlers.terminal.timeouts.script_sec
        )
        converted = [converter.convert(target, document) for document in documents]
    for item in converted:
        if item.failure is not None:
            raise ConvertScriptError(
                message=f"{item.failure.reason}: {item.failure.detail}",
                script=item.failure.script or "",
            )
    return converted


def try_convert(request: TryConvertRequest, *, handlers: Handlers) -> TryConvertResult:
    """指した配信元のファイルを、配信元の変換で Markdown にする。"""
    candidate = load_candidate(
        request.path, config=request.config, lookup=terminal_lookup(handlers.terminal)
    )
    source = candidate.source
    if source is None:
        count = len(candidate.violations) + len(candidate.script_violations)
        raise ValidationFailedError(
            message=f"{candidate.root}: 配信元の設定に違反が {count} 件あります",
            violations=[*candidate.violations, *candidate.script_violations],
            next_steps=["check_project で違反を確認してください"],
        )
    # 配信元の外を指すファイルは断る（文書のパスは基準のフォルダから解く）
    file = normalize_path(source.root / request.file)
    if not file.is_relative_to(source.root):
        raise DocumentNotFoundError(
            message=f"{request.file}: 配信元の外です", missing=[request.file]
        )
    # ファイルが範囲に当たり、除外に当たらない最初の文書の行を引く
    relative = file.relative_to(source.root).as_posix()
    table = next(
        (row for row in source.config.documents if row.enabled and row.matches(relative)), None
    )
    not_matched = DocumentNotFoundError(
        message=f"{request.file}: 文書の種類の範囲に該当する文書がありません",
        missing=[request.file],
    )
    target = Target(source, source.root, None, None, "read")
    # 当たる行が無ければ、本文のファイルが `file` の文書を持つ最初の行を引く
    table = table or _body_file_table(handlers, target, relative)
    if table is None:
        raise not_matched
    # 変換を持たない種類は Markdown にしない
    if table.converter is None:
        raise ConverterNotDefinedError(
            message=f"{table.id}: converters[] を指していない種類です", kind=table.id
        )
    documents = [
        document
        for document in handlers.store.load(target, kinds=[table.id]).documents
        if relative in (document.path, document.body_path)
    ]
    if not documents:
        raise not_matched
    converted = _convert_once(handlers, target, documents)
    return TryConvertResult(
        kind=table.id,
        converter=source.script("converters", table.converter).run[-1],
        markdown=DOCUMENT_SEPARATOR.join(item.markdown for item in converted),
    )
