"""書き込むファイルを、文書でない配信元のファイル（設定・スクリプト・スキーマ）が持つかの判定。"""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.sources.config_check import SCRIPT_TABLES

if TYPE_CHECKING:
    from project_index.features.sources.types import (
        ServedSource,
    )
    from project_index.features.write.session import WriteSession


def file_owner(session: WriteSession, path: str) -> str | None:
    """ファイルを持つ文書の説明（文書の ID か、行の管理用の YAML）。どの文書のファイルでもなければ `None`。

    同じ呼び出しの前の操作が作る・取り込む本文のファイルも、記録済みの文書の `body_path` に含まれる。
    """
    # 要素の本文のファイル
    for document in session.docs.values():
        if document.body_path == path:
            return f"文書 {document.id} のファイル"
    # 行の `paths` に該当するファイル: 要素が 0 件・読み込めないファイルも、文書の有無によらず断る
    for row in session.target.source.config.documents:
        if not row.enabled or not row.matches(path):
            continue
        # `records` の行の管理用の YAML: ファイル自体は 1 つの文書でないため、行の ID で示す
        if row.records is not None:
            return f"行 {row.id} の管理用の YAML のファイル"
        # 1 ファイル 1 文書のファイル: 読み込めた文書があればその ID、無ければ行の ID で示す
        doc_id = next((d.id for d in session.docs.values() if d.path == path), None)
        return (
            f"文書 {doc_id} のファイル" if doc_id is not None else f"行 {row.id} の文書のファイル"
        )
    return None


def non_document_owner(source: ServedSource, path: str) -> str | None:
    """配信元の文書でないファイル（設定・スクリプト・除外したファイル・スキーマ）の説明。該当しなければ `None`。

    `path` は `root` からのパス。設定・スクリプト・除外したファイル・スキーマの順に照合する。
    """
    return (
        _config_file_owner(source, path)
        or _script_owner(source, path)
        or _excluded_owner(source, path)
        or _schema_owner(source, path)
    )


def _config_file_owner(source: ServedSource, path: str) -> str | None:
    """配信元の設定のファイルなら説明を返す（`root` の外の設定のファイルは本文のファイルのパスにならない）。"""
    config_paths = {
        config_file.relative_to(source.root).as_posix()
        for config_file in source.config_files
        if config_file.is_relative_to(source.root)
    }
    return "配信元の設定のファイル" if path in config_paths else None


def _script_owner(source: ServedSource, path: str) -> str | None:
    """検査・変換・生成の行の `run` の要素が、配信元のフォルダからのパスとして指すファイルなら説明を返す。"""
    for table in SCRIPT_TABLES:
        for entry in getattr(source.config, table):
            if any(_source_path(source, item) == path for item in entry.run):
                return f"{table}[{entry.id}] のスクリプト"
    return None


def _excluded_owner(source: ServedSource, path: str) -> str | None:
    """有効な行の `paths` に該当し `exclude[]` で除外したファイルなら説明を返す。"""
    target = PurePosixPath(path)
    for row in source.config.documents:
        in_paths = any(target.full_match(pattern) for pattern in row.paths)
        if row.enabled and in_paths and row.excludes(path):
            return f"行 {row.id} で除外したファイル"
    return None


def _schema_owner(source: ServedSource, path: str) -> str | None:
    """有効な行の文字列の `schema` が指すスキーマなら説明を返す（オブジェクトはほかの配信元の参照のため照合しない）。"""
    for row in source.config.documents:
        if not row.enabled or not isinstance(row.schema_path, str):
            continue
        # スキーマのパスは配信元のフォルダからのパスのため、`root` からのパスにして比べる
        if _source_path(source, row.schema_path) == path:
            return f"documents[{row.id}].schema のスキーマ"
    return None


def _source_path(source: ServedSource, relative: str) -> str | None:
    """配信元のフォルダからの相対パスを、正規化した `root` からのパスにする（絶対パス・`root` の外は `None`）。"""
    if posixpath.isabs(relative):
        return None
    normalized = posixpath.normpath(source.config_path(relative))
    # `root` の外を指す: 本文のファイルのパスにならない
    if normalized == ".." or normalized.startswith("../"):
        return None
    return normalized
