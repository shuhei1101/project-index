"""`records` の配列へ追加する要素の保持と、ファイル全体の内容への 1 回でのまとめ。"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ruamel.yaml.comments import CommentedMap

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import set_field
from project_index.shared.json_types import YamlObject
from project_index.shared.narrowing import is_list
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip

if TYPE_CHECKING:
    from project_index.features.documents.types import Document
    from project_index.features.write.session import WriteSession


@dataclass(frozen=True)
class RecordBase:
    """要素を追加する前のファイルの、往復編集の読み込みの結果。"""

    # 読み込んだ時点の書く予定の内容（`None` は作業ツリーのファイル）。今の値と違えば結果を使わない
    pending: str | None
    source: str
    file_map: CommentedMap


@dataclass
class RecordAppends:
    """検査に合格し、まだファイルの内容へまとめていない要素。"""

    # (ファイルのパス, 種類の行の `records`) → 追加する順の要素。値を書き換えずに差し替える
    elements: dict[tuple[str, str], tuple[YamlObject, ...]] = field(
        default_factory=dict[tuple[str, str], tuple[YamlObject, ...]]
    )
    # ファイルのパス → 追加先の内容。`snapshot`・`restore` の対象にしない
    bases: dict[str, RecordBase] = field(default_factory=dict[str, RecordBase])

    def has(self, path: str) -> bool:
        """ファイルへ追加する要素を保持しているか。"""
        return any(file == path for file, _ in self.elements)

    def drop(self, path: str) -> None:
        """ファイルへ追加する要素と、追加先の内容を破棄する。"""
        self.elements = {key: value for key, value in self.elements.items() if key[0] != path}
        self.bases.pop(path, None)


def records_of(file_map: CommentedMap, records: str) -> list[object]:
    """ファイルの内容から `records` の配列を返す。"""
    rows = get_field(file_map, records)
    if not is_list(rows):
        msg = f"{records} が配列ではありません"
        raise RuntimeError(msg)
    return rows


def next_record_index(session: WriteSession, path: str, records: str) -> int:
    """次に追加する要素の、配列の中の番号を返す。"""
    file_map = _base(session, path).file_map
    # 配列の項目が無いか値が無い: まとめるときに空の配列を作る
    count = 0 if get_field(file_map, records) is None else len(records_of(file_map, records))
    return count + len(session.appends.elements.get((path, records), ()))


def append_record(
    session: WriteSession, records: str, element: YamlObject, document: Document
) -> None:
    """検査に合格した要素を保持し、その文書を今の文書に加える。"""
    elements = session.appends.elements
    key = (document.path, records)
    elements[key] = (*elements.get(key, ()), element)
    session.docs[document.id] = document
    session.file_ids.setdefault((document.path, document.kind), []).append(document.id)


def merge_record_appends(session: WriteSession, path: str) -> None:
    """保持した要素を加えたファイル全体の内容を、書く予定の内容にする。"""
    appends = session.appends
    if not appends.has(path):
        return
    base = _base(session, path)
    for (file, records), elements in appends.elements.items():
        if file != path:
            continue
        if get_field(base.file_map, records) is None:
            set_field(base.file_map, records, [])
        # 配列の最後の値がフロー形式で、直後にコメントの行がある場合、コメントは追加した全ての要素の後ろに残る
        records_of(base.file_map, records).extend(elements)
    # 元のファイルがあれば、その配列の字下げに合わせる
    session.pending[path] = dump_roundtrip(base.file_map, original=base.source or None)
    # 読み込みの結果は要素を加えた後の内容になったため、保持した要素と一緒に破棄する
    appends.drop(path)


def merge_all_record_appends(session: WriteSession) -> None:
    """要素を保持している全てのファイルを、期限を確かめてからまとめる。"""
    for path in dict.fromkeys(path for path, _ in session.appends.elements):
        session.check_deadline()
        merge_record_appends(session, path)


def _base(session: WriteSession, path: str) -> RecordBase:
    """追加先の内容を返す（無いか、書く予定の内容が変わっていれば読み込む）。"""
    pending = session.pending.get(path)
    base = session.appends.bases.get(path)
    if base is not None and base.pending is pending:
        return base
    source = _source(session, path)
    base = RecordBase(pending, source, load_roundtrip(source, file=path))
    session.appends.bases[path] = base
    return base


def _source(session: WriteSession, path: str) -> str:
    """保持した要素を含まない、ファイルの内容（無いファイルは空の文字列）。"""
    # 書く予定の内容がある: その内容（`None` は削除する予定のファイル）
    if path in session.pending:
        return session.pending[path] or ""
    absolute = session.target.base / path
    return absolute.read_text(encoding="utf-8") if absolute.is_file() else ""
