"""配信元のファイルの中身の取得。"""

from __future__ import annotations

import mimetypes
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from project_index.features.history.query import file_entry
from project_index.features.history.types import SYMLINK_MODE
from project_index.features.read.types import RawFile
from project_index.shared.errors import FileTooLargeError, SourceFileNotFoundError

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.documents.store import DocumentStore

# 1 回の応答で返却するファイルの大きさの上限（バイト）。GitHub の 1 ファイルの上限 100 MiB（非機能要件）
RAW_FILE_MAX_BYTES = 104_857_600
# 種類を決められないファイルの `Content-Type`
OCTET_STREAM = "application/octet-stream"
# gzip で圧縮したファイルの `Content-Type`（展開した後の種類にしない）
GZIP = "application/gzip"
# 範囲の外部を指す・Git の管理の区切り
_REJECTED_SEGMENTS = frozenset({"", ".", "..", ".git"})
# 端末の `mime.types` を読まず、Python の既定の表だけを持つ対応表（端末によって種類を変えない）
_MIME_TYPES = mimetypes.MimeTypes()


def get_file(
    target: Target,
    path: str,
    *,
    store: DocumentStore,
    max_bytes: int = RAW_FILE_MAX_BYTES,
) -> RawFile:
    """読み取りの場所の配信元のフォルダの下のファイルの中身と種類を返却する。"""
    parts = split_path(path)
    # 読み取りの場所が commit を持つか
    if target.commit is not None:
        # 持つ: Git の配信元。commit の blob を書き出さずに取得する
        content = _read_git(target, target.commit, parts, path, store=store, max_bytes=max_bytes)
    else:
        # 持たない: disk の配信元と Git の管理外の配信元。登録したフォルダのファイルを取得する
        content = _read_disk(target.base, parts, path, max_bytes=max_bytes)
    return RawFile(content=content, media_type=media_type_of(path))


def split_path(path: str) -> tuple[str, ...]:
    """配信元の直下からのパスを区切りの並びにし、範囲の外部を指すパスを断る。"""
    # バックスラッシュ・絶対パス・空は、区切る前に断る（`..` とリンクは解かない）
    if not path or "\\" in path or path.startswith("/"):
        raise _not_found(path)
    parts = tuple(path.split("/"))
    if any(part in _REJECTED_SEGMENTS for part in parts):
        raise _not_found(path)
    return parts


def media_type_of(path: str) -> str:
    """パスの拡張子から `Content-Type` を決める。"""
    kind, encoding = _MIME_TYPES.guess_type(path, strict=False)
    # 圧縮の拡張子か: 本文は圧縮したままのバイト列なので、展開した後の種類にしない
    if encoding == "gzip":
        return GZIP
    if encoding is not None:
        # gzip でない圧縮（bzip2・xz・br など）
        return OCTET_STREAM
    return kind if kind is not None else OCTET_STREAM


def _read_git(
    target: Target,
    commit: str,
    parts: tuple[str, ...],
    path: str,
    *,
    store: DocumentStore,
    max_bytes: int,
) -> bytes:
    """Git の配信元の commit のファイルを、リンクを解かずに大きさを確かめてから取得する。"""
    source = target.source
    repo_root = source.repo_root or source.root
    # 配信元のフォルダはリポジトリの下のフォルダのことがあるので、リポジトリの直下からのパスにする
    prefix = PurePosixPath(source.root.relative_to(repo_root).as_posix())
    entry = file_entry(repo_root, commit, str(prefix.joinpath(*parts)))
    # 無い・フォルダ・サブモジュール・シンボリックリンクは無いファイルとして断る
    if entry is None or entry.kind != "blob" or entry.mode == SYMLINK_MODE or entry.size is None:
        raise _not_found(path)
    if entry.size > max_bytes:
        raise _too_large(path, max_bytes, entry.size)
    content = store.blob_reader(target).read_bytes(entry.sha)
    # 木にあった blob を読めないのは、リポジトリから消えたとき
    if content is None:
        raise _not_found(path)
    return content


def _read_disk(base: Path, parts: tuple[str, ...], path: str, *, max_bytes: int) -> bytes:
    """登録したフォルダのファイルを、区切りごとにリンクでないことを確かめてから取得する。"""
    current = base
    for part in parts:
        current /= part
        # 途中も最後も、シンボリックリンクならリンク先によらず断る
        if current.is_symlink():
            raise _not_found(path)
    if not current.is_file():
        raise _not_found(path)
    size = current.stat().st_size
    if size > max_bytes:
        raise _too_large(path, max_bytes, size)
    return current.read_bytes()


def _not_found(path: str) -> SourceFileNotFoundError:
    """無いファイルのエラーを作る。"""
    return SourceFileNotFoundError(message=f"ファイルがありません: {path}", path=path)


def _too_large(path: str, max_bytes: int, size: int) -> FileTooLargeError:
    """大きさの上限を超えるファイルのエラーを作る。"""
    return FileTooLargeError(
        message=f"ファイルが大きさの上限 {max_bytes} バイトを超えています: {path}（{size} バイト）",
        path=path,
        limit_bytes=max_bytes,
        size_bytes=size,
    )
