"""文書のファイルの収集と読み込み。"""

from __future__ import annotations

import glob
import posixpath
import re
from datetime import date, datetime, time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypedDict, cast

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.fields import resolve_metadata
from project_index.features.documents.indexable import is_excluded_file, walk_files
from project_index.features.documents.types import Document, LoadProblem
from project_index.shared.hashing import content_hash, value_hash
from project_index.shared.narrowing import is_dict, is_list
from project_index.shared.yaml_io import YamlLoadError, dump_roundtrip, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
    from pathlib import Path

    from project_index.features.history.types import FileDates
    from project_index.features.sources.types import DocumentTable
    from project_index.shared.json_types import YamlMapping, YamlObject


def collect_files(
    root: Path, table: DocumentTable, *, files: Sequence[str] | None = None
) -> list[str]:
    """文書の行に当たるファイルを配信元の直下から集める。

    `files` は呼び出し元が `walk_files(root)` でたどったパスで、渡されたらフォルダをたどらない。
    """
    candidates = walk_files(root) if files is None else files
    return sorted({path for path in candidates if table.matches(path)})


def _compiled(patterns: Iterable[str]) -> re.Pattern[str] | None:
    """`PurePosixPath.full_match` と同じ照合を、パターンの並びを 1 つにまとめた正規表現にする。"""
    # full_match と同じく、パターンをパスとして正規化してから変換する
    sources = [
        glob.translate(str(PurePosixPath(item)), recursive=True, include_hidden=True, seps="/")
        for item in patterns
    ]
    return re.compile("|".join(f"(?:{item})" for item in sources)) if sources else None


class PathMatches:
    """PoC: 文書の行の組ごとに、パス → 当たる行の番号の対応を、ワークツリーの間で共有する。"""

    def __init__(self) -> None:
        self._memo: dict[tuple[tuple[tuple[str, ...], tuple[str, ...]], ...], dict[str, tuple[int, ...]]] = {}

    def collect(self, tables: Sequence[DocumentTable], files: Sequence[str]) -> dict[str, list[str]]:
        """行の ID → 当たるファイルの、並べ替えた一覧を返す。"""
        key = tuple((tuple(table.paths), tuple(table.exclude)) for table in tables)
        memo = self._memo.setdefault(key, {})
        unseen = [path for path in files if path not in memo]
        if unseen:
            # `/` を含む `exclude` はパス全体に、含まない値はファイル名に当てる
            rules = [
                (
                    _compiled(paths),
                    _compiled(item for item in exclude if "/" in item),
                    _compiled(item for item in exclude if "/" not in item),
                )
                for paths, exclude in key
            ]
            for path in unseen:
                name = path.rpartition("/")[2]
                memo[path] = tuple(
                    index
                    for index, (inside, outside, outside_name) in enumerate(rules)
                    if inside is not None
                    and inside.match(path)
                    and not (outside is not None and outside.match(path))
                    and not (outside_name is not None and outside_name.match(name))
                )
        found: list[list[str]] = [[] for _ in tables]
        for path in files:
            for index in memo[path]:
                found[index].append(path)
        return {table.id: sorted(set(paths)) for table, paths in zip(tables, found, strict=True)}


class _Common(TypedDict):
    """文書を作るときにファイルの全ての文書で同じ引数。"""

    path: str
    table: DocumentTable
    source_id: str
    dates: Mapping[str, FileDates]


def _as_datetime(value: object) -> datetime | None:
    """ISO 8601 の文字列・日時・日付を日時にする。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        # 日付だけの値は、その日の 0 時（端末のタイムゾーン）にする
        return datetime.combine(value, time.min).astimezone()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _timestamps(data: YamlMapping, key: str, file_dates: FileDates | None) -> datetime | None:
    """git の日時、無ければ内容の項目の日時を返す。"""
    if file_dates is not None:
        return file_dates.created if key == "created" else file_dates.updated
    return _as_datetime(data.get(key))


def resolve_body_path(path: str, value: object) -> str | None:
    """`body_file` の列の値を管理用の YAML のフォルダから解き、配信元の直下からのパスを返す。"""
    if not isinstance(value, str) or not value:
        return None
    relative = posixpath.normpath(posixpath.join(posixpath.dirname(path), value))
    if relative == ".." or relative.startswith(("../", "/")):
        return None
    return relative


def lacks_body_file(data: YamlMapping, column: str) -> bool:
    """`body_file` の行の要素が、本文のファイルを持たない要素か（列が無いか値が `None`・空の文字列）。"""
    value = get_field(data, column)
    return value is None or value == ""


def _body_file(
    root: Path,
    path: str,
    value: object,
    read_body: Callable[[str], str | None] | None = None,
) -> tuple[str, str] | None:
    """`body_file` が指すファイルの `root` からのパスと内容を返す（無い・外を指すなら `None`）。"""
    relative = resolve_body_path(path, value)
    if relative is None:
        return None
    if read_body is not None:
        # 内容は呼び出し元の読み方（commit のファイルなど）で読む
        content = read_body(relative)
        return None if content is None else (relative, content)
    target = root / relative
    try:
        if not target.resolve().is_relative_to(root.resolve()) or not target.is_file():
            return None
        return relative, target.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def _build(
    *,
    data: YamlObject,
    body: str,
    body_path: str | None,
    index: int | None,
    version: str,
    path: str,
    table: DocumentTable,
    source_id: str,
    dates: Mapping[str, FileDates],
    fallback_id: str,
) -> Document:
    """内容・本文・バージョンから 1 件の文書を作る。"""
    key_path = body_path or path
    metadata = resolve_metadata(data, table)
    document_id = str(metadata["id"]) if metadata.get("id") is not None else fallback_id
    if not metadata.get("name"):
        # `records` の要素で `body_file` が無ければ、指すファイルが無いので ID にする
        metadata["name"] = (
            document_id
            if index is not None and body_path is None
            else posixpath.splitext(posixpath.basename(key_path))[0]
        )
    file_dates = dates.get(key_path)
    return Document(
        id=document_id,
        kind=table.id,
        source_id=source_id,
        path=path,
        record_index=index,
        data=data,
        body=body,
        body_path=body_path,
        metadata=metadata,
        version=version,
        created=_timestamps(data, "created", file_dates),
        updated=_timestamps(data, "updated", file_dates),
    )


def documents_from_text(
    text: str,
    root: Path,
    path: str,
    table: DocumentTable,
    *,
    source_id: str,
    dates: Mapping[str, FileDates] | None = None,
    read_body: Callable[[str], str | None] | None = None,
) -> tuple[list[Document], list[LoadProblem]]:
    """1 つのファイルの内容の文字列を、文書の行に従って 1 件以上の文書にする。"""
    dates = dates or {}
    common: _Common = {"path": path, "table": table, "source_id": source_id, "dates": dates}
    try:
        loaded = load_yaml(text, file=path)
    except YamlLoadError as error:
        return [], [
            LoadProblem(
                path=path,
                reason="unreadable",
                detail=str(error),
                line=error.line,
                column=error.column,
            )
        ]
    if not is_dict(loaded):
        return [], [
            LoadProblem(path=path, reason="not_mapping", detail="最上位が辞書ではありません")
        ]
    # YAML から読んだ辞書のキーは文字列として扱う
    data = cast("YamlObject", loaded)
    if table.records is None:
        return [
            _build(
                data=data,
                body=text,
                body_path=None,
                index=None,
                version=content_hash(text),
                fallback_id=path,
                **common,
            )
        ], []
    return _record_documents(data, table.records, root, common, read_body)


def _record_documents(
    loaded: YamlObject,
    records_key: str,
    root: Path,
    common: _Common,
    read_body: Callable[[str], str | None] | None,
) -> tuple[list[Document], list[LoadProblem]]:
    """`records` の配列の要素ごとに文書を作る。"""
    path = common["path"]
    table = common["table"]
    records = get_field(loaded, records_key)
    documents: list[Document] = []
    problems: list[LoadProblem] = []
    for index, record in enumerate(records if is_list(records) else []):
        if not is_dict(record):
            problems.append(
                LoadProblem(
                    path=path,
                    reason="not_mapping",
                    detail=f"{records_key}[{index}] が辞書ではありません",
                )
            )
            continue
        data = cast("YamlObject", record)
        body_path: str | None = None
        # 本文のファイルを持つ行で、要素が本文のファイルを指すか
        if table.body_file is not None and not lacks_body_file(data, table.body_file):
            # 指す: 本文のファイルを読み、無い・配信元の外を指すなら除く
            value = get_field(data, table.body_file)
            found = _body_file(root, path, value, read_body)
            if found is None:
                problems.append(
                    LoadProblem(
                        path=path,
                        reason="missing_body_file",
                        detail=f"{records_key}[{index}] の {table.body_file}（{value}）が指すファイルがありません",
                    )
                )
                continue
            body_path, body = found
            fallback_id = body_path
        else:
            # 本文のファイルを持たない行と要素: 要素を本文にする
            body = dump_roundtrip(record)  # pyright: ignore[reportArgumentType]
            fallback_id = f"{path}#{index}"
        documents.append(
            _build(
                data=data,
                body=body,
                body_path=body_path,
                index=index,
                # 本文のファイルを持つ要素は、本文だけが変わってもバージョンが変わる
                version=value_hash(record if body_path is None else [record, body]),
                fallback_id=fallback_id,
                **common,
            )
        )
    return documents, problems


def load_file(
    root: Path,
    path: str,
    table: DocumentTable,
    *,
    source_id: str,
    dates: Mapping[str, FileDates] | None = None,
) -> tuple[list[Document], list[LoadProblem]]:
    """1 つのファイルを読み、文書の行に従って 1 件以上の文書にする。"""
    try:
        text = (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [], [LoadProblem(path=path, reason="unreadable", detail=str(error))]
    return documents_from_text(text, root, path, table, source_id=source_id, dates=dates)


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
    `files` は呼び出し元が `walk_files(root)` でたどったパスで、渡されたらフォルダをたどらない。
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
    ignored_files = {path for path in ignored if not path.endswith("/")}
    return sorted(
        path
        for path in candidates
        if path not in excluded
        and not table.excludes(path)
        and not is_excluded_file(root, path)
        # ほかの行の文書として配信するファイルは、管理用の YAML に記載しない
        and not any(other.matches(path) for other in others)
        # より深いフォルダの管理用の YAML の範囲は、その管理用の YAML の側で数える
        and not path.startswith(nested_prefixes)
        # Git の配信元で Git が無視するファイルは、配信できないため記載しない
        and path not in ignored_files
        and not path.startswith(ignored_prefixes)
    )
