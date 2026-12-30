"""`converters[]` の実行と結果のキャッシュ。"""

import hashlib
import logging
from typing import TYPE_CHECKING

from project_index.features.access.types import Target, script_at
from project_index.features.convert.types import Converted, ConvertFailure
from project_index.features.sources.scripts import run_script_at, script_stamp
from project_index.shared.child_process import ScriptError, ScriptFailedError, ScriptTimeoutError
from project_index.shared.errors import ConverterNotDefinedError
from project_index.shared.files import replace_file
from project_index.shared.hashing import value_hash
from project_index.shared.use_order import UseOrder
from project_index.shared.version import RUNNING_VERSION

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document

logger = logging.getLogger(__name__)

CONVERT_CACHE_KEEP = 2000
# converters[] のスクリプトへ、参照しているリビジョンを解いた commit を指定する環境変数の名前
COMMIT_ENV = "PROJECT_INDEX_COMMIT"

__all__ = ["COMMIT_ENV", "CONVERT_CACHE_KEEP", "ConvertService", "run_script_at"]


class ConvertService:
    """文書の種類が指す `converters[]` のスクリプトで、文書を Markdown にする。"""

    def __init__(self, cache_dir: Path, store: DocumentStore, timeout_sec: float) -> None:
        self.cache_dir = cache_dir
        self.store = store
        self.timeout_sec = timeout_sec
        # キャッシュのファイルをこのプロセスで使用した順（削除する順を決める）
        self._order = UseOrder()

    def _cache_path(
        self, target: Target, document: Document, converter: str, run: list[str]
    ) -> Path:
        """`converters[]` の結果のキャッシュのファイルを返す。"""
        at = script_at(target)
        # クローン本体で config_commit があればスクリプトはその commit から取り出して動かすため commit で、
        # それ以外（ワークツリー・disk・Git の管理外の配信元）は作業ツリーのスクリプトの状態で区別する
        script_state = (
            at[1]
            if at is not None
            else script_stamp(target.config_base, run, use_git=target.source.is_git)
        )
        # project-index が持つ変換（`project-index prompt-doc`）の出力は project-index の更新で変わるため、バージョンも含める
        parts = (
            target.source.id,
            document.kind,
            converter,
            document.version,
            value_hash(run),
            RUNNING_VERSION,
            script_state,
        )
        name = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{_source_prefix(target.source.id)}-{name}.md"

    def _prune(self, current: Path) -> None:
        """キャッシュが `CONVERT_CACHE_KEEP` を超えたら、使用した順の古いものから消す（今のものは残す）。"""
        files = [item for item in self.cache_dir.glob("*.md") if item.is_file()]
        excess = len(files) - CONVERT_CACHE_KEEP
        if excess <= 0:
            return
        for item in self._order.oldest_first(item for item in files if item != current)[:excess]:
            item.unlink(missing_ok=True)
            self._order.forget(item)

    def _run_converter(
        self, target: Target, document: Document, converter: str
    ) -> str | ConvertFailure:
        """`converters[]` のスクリプトで Markdown にする（`cache` の行はキャッシュがあればそれを使う）。"""
        entry = target.source.script("converters", converter)
        cache = self._cache_path(target, document, converter, entry.run) if entry.cache else None
        cached = _read_cache(cache) if cache is not None else None
        if cache is not None and cached is not None:
            self._order.touch(cache)
            return cached
        script = " ".join(entry.run)
        try:
            result = run_script_at(
                entry.run,
                cwd=target.config_base,
                stdin=document.body,
                timeout_sec=self.timeout_sec,
                at=script_at(target),
                # commit が無い場所では、サーバーの環境の同じ名前の値も除く
                env={COMMIT_ENV: target.commit},
            )
        except ScriptTimeoutError:
            return ConvertFailure(
                reason="timeout",
                kind=document.kind,
                script=script,
                detail=f"{self.timeout_sec:g} 秒",
            )
        except ScriptFailedError as error:
            return ConvertFailure(
                reason="exit", kind=document.kind, script=script, detail=error.reason
            )
        except ScriptError as error:
            return ConvertFailure(
                reason="not_runnable", kind=document.kind, script=script, detail=error.reason
            )
        # `cache: false` の行の変換はキャッシュに保存しない
        if cache is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            replace_file(cache, result.stdout)
            self._order.touch(cache)
            self._prune(cache)
        return result.stdout

    def convert(self, target: Target, document: Document) -> Converted:
        """`converters[]` を指す種類の 1 件の文書を Markdown にする。"""
        table = target.source.table(document.kind)
        # 種類が converters[] を指さなければ、変換する対象が無い
        if table.converter is None:
            raise ConverterNotDefinedError(
                message=f"{document.kind}: converters[] を指していない種類です",
                kind=document.kind,
            )
        produced = self._run_converter(target, document, table.converter)
        if isinstance(produced, ConvertFailure):
            return Converted(markdown="", failure=produced)
        return Converted(markdown=produced)

    def clear(self) -> None:
        """`cache_dir` のキャッシュを全て消す（保存中の一時ファイルは残す）。"""
        self._order.clear()
        for item in self.cache_dir.glob("*.md"):
            item.unlink(missing_ok=True)

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元以外の変換の結果のファイルを消す（保存中の一時ファイルは残す）。"""
        if not self.cache_dir.is_dir():
            return
        prefixes = {_source_prefix(source_id) for source_id in kept}
        for item in list(self.cache_dir.glob("*.md")):
            # 配信元の接頭辞の無い名前のファイルも消す
            if item.name.partition("-")[0] not in prefixes:
                item.unlink(missing_ok=True)
                self._order.forget(item)


def _read_cache(path: Path) -> str | None:
    """キャッシュの内容を返却する（無いか、読み込む前に削除されたら `None`）。"""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _source_prefix(source_id: str) -> str:
    """変換の結果のファイル名の先頭に付ける、配信元の ID のハッシュを返却する。"""
    # 配信元の ID は区切りの `-` を含むため、そのままは使用しない
    return hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:16]
