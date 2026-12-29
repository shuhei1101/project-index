"""種類のスキーマの、ファイル・リビジョン・起動時ごとのキャッシュ。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from project_index.features.documents.file_cache import table_hash
from project_index.features.documents.schema import startup_schema
from project_index.shared.files import file_stamp
from project_index.shared.narrowing import as_yaml_object, is_dict
from project_index.shared.schema_refs import resolve_schema_refs
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path, PurePosixPath

    from project_index.features.sources.types import DocumentTable, ServedSource
    from project_index.shared.json_types import YamlObject

# スキーマのファイルと `$ref` の参照先のファイルの絶対パス → 更新日時と大きさ（無いファイルは `None`）
type _FileStamps = dict[Path, tuple[int, int] | None]


class SchemaCache:
    """スキーマのファイル・リビジョンのスキーマ・起動時のスキーマの `$ref` を解いた結果を持つ。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # スキーマのファイルの絶対パス → (読み込んだファイルの更新日時と大きさ, `$ref` を解いたスキーマ)
        self._schemas: dict[Path, tuple[_FileStamps, YamlObject]] = {}
        # (`repo_root`, commit, スキーマのファイルの `repo_root` からのパス) → `$ref` を解いたスキーマ
        self._revision_schemas: dict[tuple[Path, str, str], YamlObject] = {}
        # (配信元の ID, 文書の行の ID, 文書の行の定義のハッシュ) → `$ref` を解いた起動時のスキーマ
        self._startup_schemas: dict[tuple[str, str, str], YamlObject] = {}
        # `clear`・`retain_sources` のたびに増やし、破棄の前に解き始めたスキーマを書き戻さない
        self._generation = 0

    def file_schema(self, path: Path) -> YamlObject | None:
        """スキーマのファイルの `$ref` を解いた結果を返却する（無い・読めない・辞書でなければ `None`）。"""
        with self._lock:
            cached = self._schemas.get(path)
        # スキーマのファイルと参照先のファイルが、どれも変わっていない
        if cached is not None and all(file_stamp(file) == at for file, at in cached[0].items()):
            return cached[1]
        # 読む前に記録し、読んでいる間の書き換えを次の呼び出しで検出する
        stamps: _FileStamps = {path: file_stamp(path)}

        def record(target: Path) -> None:
            if target not in stamps:
                stamps[target] = file_stamp(target)

        try:
            raw = load_yaml(path.read_text(encoding="utf-8"), file=str(path))
        except OSError, UnicodeDecodeError, YamlLoadError:
            return None
        if not is_dict(raw):
            return None
        resolved = resolve_schema_refs(as_yaml_object(raw), path, on_read=record)
        with self._lock:
            self._schemas[path] = (stamps, resolved)
        return resolved

    def startup_schema(self, source: ServedSource, table: DocumentTable) -> YamlObject:
        """起動時のスキーマの `$ref` を解いた結果を、配信元と行の定義ごとに 1 回だけ作って返却する。"""
        # ワークツリーの設定で作り直した配信元は、行の定義（`schema` の `ref` など）が違えば別のキーになる
        key = (source.id, table.id, table_hash(table))
        with self._lock:
            cached = self._startup_schemas.get(key)
            generation = self._generation
        if cached is not None:
            return cached
        resolved = startup_schema(source, table)
        with self._lock:
            # 解いている間に破棄された: 古い配信元のスキーマかもしれないので記録しない
            if generation == self._generation:
                self._startup_schemas[key] = resolved
        return resolved

    def revision_schema(
        self,
        key: tuple[Path, str, str],
        path: PurePosixPath,
        startup: YamlObject,
        base: Path,
        *,
        read: Callable[[str], str | None],
    ) -> YamlObject:
        """リビジョンの種類のスキーマを、commit とスキーマのファイルの相対パスでキャッシュして返却する。

        `path` はスキーマのファイルの `repo_root` からの相対パスで、`read` はその相対パスのファイルを
        commit の blob から読む関数（commit を書き出さない）。
        """
        with self._lock:
            cached = self._revision_schemas.get(key)
        if cached is not None:
            return cached
        text = read(path.as_posix())
        # ファイルが無い・UTF-8 で読めない: 起動時のスキーマ
        if text is None:
            return resolve_schema_refs(startup, base)
        try:
            raw = load_yaml(text, file=path.as_posix())
        except YamlLoadError:
            return resolve_schema_refs(startup, base)
        # 辞書でない: 起動時のスキーマ
        if not is_dict(raw):
            return resolve_schema_refs(startup, base)
        # `$ref` の参照先も同じ commit の blob から読んで解く
        resolved = resolve_schema_refs(as_yaml_object(raw), path, read=read)
        with self._lock:
            self._revision_schemas[key] = resolved
        return resolved

    def invalidate(self, paths: set[Path]) -> None:
        """書き込んだファイルを、スキーマのファイルか `$ref` の参照先に持つキャッシュを捨てる。"""
        # 参照先は、シンボリックリンクを解いたパスで記録している
        written = paths | {path.resolve() for path in paths}
        with self._lock:
            for path in [
                path for path, (files, _) in self._schemas.items() if not written.isdisjoint(files)
            ]:
                del self._schemas[path]

    def prune(self, held: set[tuple[Path, str]]) -> None:
        """文書を保持していない commit と、無くなったファイルのスキーマを捨てる。"""
        with self._lock:
            paths = list(self._schemas)
        missing = [path for path in paths if not path.is_file()]
        with self._lock:
            for path in missing:
                self._schemas.pop(path, None)
            for key in [key for key in self._revision_schemas if key[:2] not in held]:
                del self._revision_schemas[key]

    def count(self) -> int:
        """保持しているスキーマの数を返却する。"""
        with self._lock:
            return len(self._schemas) + len(self._revision_schemas) + len(self._startup_schemas)

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元以外の起動時のスキーマを捨てる。"""
        with self._lock:
            for key in [key for key in self._startup_schemas if key[0] not in kept]:
                del self._startup_schemas[key]
            self._generation += 1

    def clear(self) -> None:
        """全てのスキーマのキャッシュを捨てる。"""
        with self._lock:
            self._schemas.clear()
            self._revision_schemas.clear()
            self._startup_schemas.clear()
            self._generation += 1
