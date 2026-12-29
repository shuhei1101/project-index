"""文書のファイルの収集と、内容の文字列からの文書の作成。"""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from project_index.features.documents.file_contents import WorktreeContents, decode_text
from project_index.features.documents.indexable import is_excluded_file, walk_files
from project_index.features.documents.parse_build import build_documents, parse_text, with_dates
from project_index.features.documents.parsed import ParsedBody, ParsedFileKey
from project_index.shared.hashing import blob_sha

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
    from pathlib import Path

    from project_index.features.documents.types import Document, LoadProblem
    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable


def collect_files(
    root: Path, table: DocumentTable, *, files: Sequence[str] | None = None
) -> list[str]:
    """文書の行に当たるファイルを配信元の直下から集める。

    `files` は呼び出し元が `walk_files(root)` か commit のファイルの一覧で得た正規化済みのパスで、
    渡されたらフォルダをたどらない。
    """
    candidates = walk_files(root) if files is None else files
    # パスは正規化済みのため、パスごとの正規化を省いて照合する
    matcher = table.path_matcher
    return sorted({path for path in candidates if matcher.matches(path)})


def documents_from_text(
    text: str,
    root: Path,
    path: str,
    table: DocumentTable,
    *,
    source_id: str,
    dates: Mapping[str, FileDates] | None = None,
    read_body: Callable[[str], str | None] | None = None,
    first_index: int = 0,
) -> tuple[list[Document], list[LoadProblem]]:
    """1 つのファイルの内容の文字列を、文書の行に従って 1 件以上の文書にする。

    `records` の配列の一部だけを持つ内容では、最初の要素のファイル全体での番号を `first_index` に渡す。
    """
    # 改行を LF に統一し、ファイルから読んだ文書と同じ本文にする
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    key = ParsedFileKey(
        source_id=source_id,
        path=path,
        content_sha=_text_sha(text),
        # この解析結果は保存も共有もしないため、行の定義を区別しない
        table_hash="",
    )
    parsed = parse_text(text, key, table, first_index=first_index)

    def body_of(body_path: str) -> ParsedBody | None:
        body = _read_text(root, body_path) if read_body is None else read_body(body_path)
        return None if body is None else ParsedBody(_text_sha(body), body)

    documents, problems = build_documents(parsed, table, body_of)
    return [with_dates(document, dates or {}) for document in documents], problems


def _text_sha(text: str) -> str:
    """文字列を UTF-8 にした内容の SHA を返却する。"""
    return blob_sha(text.encode("utf-8", "surrogatepass"))


def _read_text(root: Path, path: str) -> str | None:
    """`root` の本文のファイルを読む（無い・外を指す・UTF-8 で読めないなら `None`）。"""
    data = WorktreeContents(root, use_index=False).read_body(path)
    try:
        return None if data is None else decode_text(data)
    except UnicodeDecodeError:
        return None


def unindexed_files(
    root: Path,
    index_path: str,
    body_paths: Collection[str],
    table: DocumentTable,
    *,
    files: Sequence[str] | None = None,
    others: Sequence[DocumentTable] = (),
    nested_dirs: Collection[str] = (),
    ignored: Collection[str] = (),
) -> list[str]:
    """管理用の YAML のフォルダの配下で、どの行も指していないファイルを `root` からのパスで返す。

    行の `exclude` に当たるファイルと、除外の条件に当たるファイルと、`others` のどれかの行の文書になるファイルと、
    `nested_dirs`（より深いフォルダの管理用の YAML のフォルダ）の配下のファイルと、
    `ignored`（Git が無視するパス。`/` で終わる値はフォルダ）に当たるファイルは数えない。
    `files` は呼び出し元が `walk_files(root)` でたどったパスか、書き込んだ 1 件のパスで、
    どちらも正規化済みに限る。渡されたらフォルダをたどらない。
    """
    start = posixpath.dirname(index_path) or "."
    candidates: Iterable[str]
    if files is None:
        candidates = walk_files(root, start=start)
    elif start == ".":
        # 管理用の YAML が配信元の直下にある: たどった全てのパスが配下
        candidates = files
    else:
        # たどったパスのうち、管理用の YAML のフォルダの配下だけを見る
        prefix = f"{start}/"
        candidates = [path for path in files if path.startswith(prefix)]
    excluded = {index_path, *body_paths}
    nested_prefixes = tuple(f"{folder}/" for folder in nested_dirs)
    # Git が無視するパス: `/` で終わる値はフォルダの配下、それ以外は同じパスに当てる
    ignored_prefixes = tuple(path for path in ignored if path.endswith("/"))
    # `/` で終わる値はファイルのパスと一致しないため、フォルダの値を含めたまま照合する
    ignored_files = set(ignored)
    # パスは正規化済みのため、パスごとの正規化を省いて照合する
    matcher = table.path_matcher
    other_matchers = [other.path_matcher for other in others]
    return sorted(
        path
        for path in candidates
        if path not in excluded
        and not matcher.excludes(path)
        and not is_excluded_file(root, path)
        # ほかの行の文書として配信するファイルは、管理用の YAML に記載しない
        and not any(other.matches(path) for other in other_matchers)
        # より深いフォルダの管理用の YAML の範囲は、その管理用の YAML の側で数える
        and not path.startswith(nested_prefixes)
        # Git の配信元で Git が無視するファイルは、配信できないため記載しない
        and path not in ignored_files
        and not path.startswith(ignored_prefixes)
    )
