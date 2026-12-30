"""一時ファイルからのファイルの置き換えと、ファイルの変更を判定する値の取得。"""

import contextlib
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

# 複数のファイルを同時に置き換えるスレッドの数の上限（待ちの大半は `os.fsync`）。
# 1,000 件の実測の最大は、8 並列で 2.6 秒、16 並列で 1.4 秒、32 並列で 0.8 秒。32 並列で短縮できる時間は書き込みの期限に
# 対して小さいため、ディスクへの同時の書き込みが少ない 16 にする
REPLACE_WORKERS = 16


def file_stamp(path: Path) -> tuple[int, int] | None:
    """ファイルの更新日時（ナノ秒）と大きさを返却する（`stat` できなければ `None`）。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def replace_file(path: Path, content: str) -> None:
    """同じフォルダの一時ファイルに書いてから置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            temp.unlink(missing_ok=True)
            raise
    try:
        # 既にあるファイルのパーミッションを引き継ぐ（無いか、直前に削除されたら引き継がない）
        with contextlib.suppress(FileNotFoundError):
            shutil.copymode(path, temp)
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def replace_files(contents: Mapping[Path, str | None]) -> None:
    """複数のファイルを並列に置き換えるか削除し（内容が `None`）、全てが終わるまで待つ。"""
    if not contents:
        return
    executor = ThreadPoolExecutor(max_workers=min(REPLACE_WORKERS, len(contents)))
    try:
        futures = [executor.submit(_replace_or_delete, *item) for item in contents.items()]
        for future in futures:
            future.result()
    finally:
        # 失敗したときは開始していない分を取り消し、開始した分の終了を待ってから例外を伝える
        executor.shutdown(wait=True, cancel_futures=True)


def _replace_or_delete(path: Path, content: str | None) -> None:
    """内容があればファイルを置き換え、`None` ならファイルを消す（無くてもよい）。"""
    if content is None:
        path.unlink(missing_ok=True)
    else:
        replace_file(path, content)
