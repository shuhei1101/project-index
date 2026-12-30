"""作業ツリーのファイルか commit の blob の、内容の SHA と内容の取得。"""

import time
from typing import TYPE_CHECKING, Protocol

from project_index.integrations.git import clean_blobs
from project_index.shared.hashing import blob_sha

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from project_index.features.history.blob import BlobReader

# これより少ないファイルの SHA は、git を起動せずに内容から求める
GIT_MIN_FILES = 8
# 読み込みの開始時刻との比較に加える余裕（ファイルの日時の刻みと、日時を付けるホストとの時刻のずれを含める）。
# `/mnt/c` のファイルで Windows と WSL の時刻のずれがこの値を超えると、読み込み中の編集を検知できない
CHANGE_MARGIN_NS = 2_000_000_000
# 無いファイルの（更新日時, 大きさ）
MISSING_STAMP = (-1, -1)


def decode_text(data: bytes) -> str:
    """ファイルの内容を、改行を LF に統一した文字列にする（UTF-8 で読めなければ `UnicodeDecodeError`）。"""
    # CRLF のファイルでも、commit の blob から読む文書の本文とバージョンを、作業ツリーの文書と一致させる
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


class FileContents(Protocol):
    """解析結果の読み込みが使用する、SHA と内容の取得のインターフェース（パスは配信元の直下から）。"""

    def sha(self, path: str) -> str:
        """ファイルの内容の SHA を返却する（読めない場合は `OSError`）。"""
        ...

    def read(self, path: str) -> bytes:
        """ファイルの内容を返却する（読めない場合は `OSError`）。"""
        ...

    def body_sha(self, path: str) -> str | None:
        """本文のファイルの内容の SHA を返却する（無い・配信元の外を指すファイルは `None`）。"""
        ...

    def read_body(self, path: str) -> bytes | None:
        """本文のファイルの内容を返却する（無い・配信元の外を指すファイルは `None`）。"""
        ...


class WorktreeContents:
    """作業ツリーのファイルの内容を、Git の索引の SHA を使用して取得する。"""

    def __init__(self, root: Path, *, use_index: bool) -> None:
        self.root = root
        # パス → 内容の SHA。求めたものを使い回す
        self._shas: dict[str, str | None] = {}
        # 初めての SHA の取得で、変更の無いファイルの SHA を `_shas` に入れるか
        self._use_index = use_index
        self._started_ns = time.time_ns()
        # 本文のファイルのパス → SHA を求める前に取得した（更新日時, 大きさ）
        self._stamps: dict[str, tuple[int, int]] = {}

    def sha(self, path: str) -> str:
        """ファイルの内容の SHA を返却する。"""
        self._load_index()
        found = self._shas.get(path)
        if found is None:
            found = self._shas[path] = blob_sha(self.read(path))
        return found

    def read(self, path: str) -> bytes:
        """ファイルの内容をバイト列で返却する。"""
        return (self.root / path).read_bytes()

    def body_sha(self, path: str) -> str | None:
        """本文のファイルの内容の SHA を、更新日時と大きさを記録してから返却する。"""
        if path in self._stamps:
            return self._shas.get(path)
        try:
            stat = (self.root / path).stat()
        except OSError:
            self._stamps[path] = MISSING_STAMP
            self._shas[path] = None
            return None
        self._stamps[path] = (stat.st_mtime_ns, stat.st_size)
        # 読み込みの開始より前から変わっていない: 索引の SHA を使用する
        # （更新日時は利用者が元に戻せるため、状態の変更日時で判定する）
        if stat.st_ctime_ns < self._started_ns - CHANGE_MARGIN_NS:
            self._load_index()
            found = self._shas.get(path)
            if found is not None:
                return found
        # 索引の SHA が `stat` より古い可能性があるか、索引に無い: `stat` より後の内容から求める
        data = self.read_body(path)
        found = self._shas[path] = None if data is None else blob_sha(data)
        return found

    def read_body(self, path: str) -> bytes | None:
        """本文のファイルの内容をバイト列で返却する。"""
        target = self.root / path
        try:
            # シンボリックリンクを解いて配信元の外を指すファイルは読まない
            if not target.resolve().is_relative_to(self.root.resolve()) or not target.is_file():
                return None
            return target.read_bytes()
        except OSError:
            return None

    def body_stamp(self, path: str) -> tuple[int, int]:
        """`body_sha` が SHA を求める前に取得した、更新日時と大きさを返却する。"""
        return self._stamps[path]

    def _load_index(self) -> None:
        """初めての呼び出しで、変更の無いファイルの SHA を取得する。"""
        if self._use_index:
            self._use_index = False
            # 先に内容から求めた SHA を、索引の SHA に置き換えない
            self._shas = {**clean_blobs(self.root), **self._shas}


class CommitContents:
    """commit の blob の内容を、書き出さずに取得する。"""

    def __init__(self, blobs: Mapping[str, str], prefix: str, reader: BlobReader) -> None:
        # `repo_root` からのパス → blob の SHA
        self.blobs = blobs
        # `repo_root` からの配信元の直下のパス。直下が同じなら空
        self.prefix = prefix
        self.reader = reader

    def sha(self, path: str) -> str:
        """ファイルの blob の SHA を返却する。"""
        found = self.body_sha(path)
        if found is None:
            raise FileNotFoundError(path)
        return found

    def read(self, path: str) -> bytes:
        """ファイルの blob の内容を返却する。"""
        data = self.read_body(path)
        if data is None:
            raise FileNotFoundError(path)
        return data

    def body_sha(self, path: str) -> str | None:
        """本文のファイルの blob の SHA を返却する。"""
        return self.blobs.get(f"{self.prefix}/{path}" if self.prefix else path)

    def read_body(self, path: str) -> bytes | None:
        """本文のファイルの blob の内容を返却する。"""
        sha = self.body_sha(path)
        return None if sha is None else self.reader.read_bytes(sha)
