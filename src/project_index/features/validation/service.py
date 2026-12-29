"""文書の検査をまとめて通す。"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Literal

from project_index.features.access.types import Target, script_at
from project_index.features.sources.scripts import run_script_at, script_stamp
from project_index.features.validation.check_slots import CheckSlots
from project_index.features.validation.markdown import (
    MarkdownCheck,
    changed_markdown,
    check_markdown_values,
)
from project_index.features.validation.rules import (
    check_id_format,
    check_related,
    check_schema,
)
from project_index.features.validation.scripts import (
    batch_validator_input,
    parse_batch_validator_output,
    parse_validator_output,
)
from project_index.shared.child_process import ScriptError
from project_index.shared.errors import Violation
from project_index.shared.hashing import value_hash
from project_index.shared.timeouts import timeout_limit

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document
    from project_index.features.sources.schema_ref import SchemaRef
    from project_index.features.sources.types import ScriptEntry, ServedSource
    from project_index.shared.deadline import Deadline
    from project_index.shared.json_types import YamlMapping

logger = logging.getLogger(__name__)

VALIDATOR_ON_READ_CACHE = 4096
# 削除の時点の `validators[]` に `delete` を指定する環境変数
VALIDATE_ON_ENV = "PROJECT_INDEX_VALIDATE_ON"
# 同じ呼び出しで削除する文書の `id` を 1 行に 1 件で指定する環境変数
DELETE_IDS_ENV = "PROJECT_INDEX_DELETE_IDS"
# 同じ呼び出しで改名し、文書が無くなった改名前の `id` を 1 行に 1 件で指定する環境変数
RENAMED_IDS_ENV = "PROJECT_INDEX_RENAMED_IDS"

type _ReadKey = tuple[str, str, str, str, str, str, str]
# (基準のフォルダ, `run`, Git の配信元か) → スクリプトの状態
type ScriptStamps = dict[tuple[str, tuple[str, ...], bool], str]

__all__ = [
    "DELETE_IDS_ENV",
    "RENAMED_IDS_ENV",
    "VALIDATE_ON_ENV",
    "VALIDATOR_ON_READ_CACHE",
    "DocumentChecker",
    "run_script_at",
]


def _schema_file(schema_path: str | SchemaRef | None) -> str:
    """違反に書くスキーマのファイル（ほかの配信元の参照は `{配信元}:{パス}@{リビジョン}`）。"""
    if schema_path is None:
        return ""
    if isinstance(schema_path, str):
        return schema_path
    return f"{schema_path.source}:{schema_path.path}@{schema_path.ref}"


class DocumentChecker:
    """1 件の文書に全ての検査を通し、違反をまとめて返す。"""

    def __init__(self, store: DocumentStore, timeout_sec: float) -> None:
        self.store = store
        self.timeout_sec = timeout_sec
        # 書き込みと削除で起動する検査の数を、サーバー全体で制限する
        self.slots = CheckSlots()
        self._read_cache: OrderedDict[_ReadKey, list[Violation]] = OrderedDict()
        self._lock = threading.Lock()

    def run_validator(
        self,
        target: Target,
        document: Document,
        validator_id: str,
        deadline: Deadline | None = None,
        env: Mapping[str, str | None] | None = None,
    ) -> tuple[list[Violation], bool]:
        """検査のスクリプト 1 つを動かし、違反と、動かせたかを返す。"""
        with self.slots.hold(deadline):
            stdout, failure = self._run_script(target, document.body, validator_id, deadline, env)
        if failure is not None:
            return [failure], False
        return parse_validator_output(stdout, validator_id=validator_id), True

    def _run_batch(
        self,
        target: Target,
        documents: Sequence[Document],
        validator_id: str,
        deadline: Deadline | None = None,
        *,
        env: Mapping[str, str | None] | None = None,
    ) -> tuple[list[list[Violation]], bool]:
        """`input: documents` の検査のスクリプト 1 つを、文書の配列を標準入力にして 1 回動かす。"""
        stdin = batch_validator_input(documents)
        with self.slots.hold(deadline):
            stdout, failure = self._run_script(target, stdin, validator_id, deadline, env)
        if failure is not None:
            return [[failure] for _ in documents], False
        return (
            parse_batch_validator_output(stdout, validator_id=validator_id, count=len(documents)),
            True,
        )

    def _run_script(
        self,
        target: Target,
        stdin: str,
        validator_id: str,
        deadline: Deadline | None,
        env: Mapping[str, str | None] | None,
    ) -> tuple[str, Violation | None]:
        """枠を確保した中で検査のスクリプトを動かし、標準出力と、動かせなかったときの違反を返す。"""
        entry = target.source.script("validators", validator_id)
        limit, key = self.timeout_sec, timeout_limit("script_sec")[1]
        if deadline is not None:
            limit, key = deadline.limited(limit, key)
        try:
            result = run_script_at(
                entry.run,
                cwd=target.config_base,
                stdin=stdin,
                timeout_sec=limit,
                limit_key=key,
                at=script_at(target),
                env=env,
            )
        except ScriptError as error:
            # 期限で止めたスクリプトは、違反ではなく期限の超過にする
            if deadline is not None:
                deadline.check()
            message = " ".join(error.reason.split())
            rule = f"{validator_id}: 検査を実行できませんでした（{message}）"
            return "", Violation(path="$", rule=rule)
        if deadline is not None:
            deadline.check()
        return result.stdout, None

    def check(
        self,
        target: Target,
        document: Document,
        *,
        on: Literal["read", "write"],
        new: bool = False,
        deadline: Deadline | None = None,
        stamps: ScriptStamps | None = None,
        defer_batch: bool = False,
    ) -> list[Violation]:
        """スキーマ・ID の形・関連の種類・`validators[]` を順に通す。

        `defer_batch` のときは `input: documents` の行を実行しない（呼び出し元が `check_batch` でまとめて実行する）。
        """
        source = target.source
        table = source.table(document.kind)
        violations = self.check_rules(target, document, new=new)
        # SQLite の表の行は、検査を持たない
        validators = [] if table.sqlite is not None else table.validators
        for validator_id in validators:
            entry = source.script("validators", validator_id)
            if on not in entry.on or (defer_batch and entry.input == "documents"):
                continue
            violations.extend(
                self._validate(
                    target, document, validator_id, on=on, deadline=deadline, stamps=stamps
                )
            )
        return violations

    def check_rules(
        self, target: Target, document: Document, *, new: bool = False
    ) -> list[Violation]:
        """スクリプトを使用しない検査（スキーマ・ID の形・関連の種類）を順に通す。"""
        source = target.source
        table = source.table(document.kind)
        # SQLite の表の行: データを持つアプリの行をそのまま配信し、スキーマも検査も持たない
        if table.sqlite is not None:
            return []
        violations: list[Violation] = []
        schema = self.store.row_schema(target, document.kind)
        violations.extend(
            check_schema(document.data, schema, schema_file=_schema_file(table.schema_path))
        )
        # 新規の文書で ID の列の値を持つ: ids.format の形を確認する（ID がパスの文書は確認しない）
        if new and document.metadata.get("id") is not None:
            violations.extend(
                check_id_format(document.id, source.config.ids_format, kind=document.kind)
            )
        violations.extend(check_related(document.metadata, source.config.related_types))
        return violations

    def check_delete(
        self,
        target: Target,
        document: Document,
        *,
        delete_ids: Sequence[str],
        deadline: Deadline | None = None,
    ) -> list[Violation]:
        """`on` に `delete` を持つ `validators[]` を、削除する文書の `id` を環境変数に指定して実行する。"""
        source = target.source
        table = source.table(document.kind)
        env = {VALIDATE_ON_ENV: "delete", DELETE_IDS_ENV: "\n".join(delete_ids)}
        violations: list[Violation] = []
        for validator_id in table.validators:
            entry = source.script("validators", validator_id)
            # 削除の時点を持たない検査は実行しない（スキーマ・ID の形・関連の種類も検査しない）。
            # `input: documents` の行は呼び出し元が `check_batch` でまとめて実行する
            if "delete" not in entry.on or entry.input == "documents":
                continue
            # 削除の検査はキャッシュしない
            found, _ = self.run_validator(target, document, validator_id, deadline, env=env)
            violations.extend(found)
        return violations

    def check_batch(
        self,
        target: Target,
        documents: Sequence[Document],
        *,
        on: Literal["write", "delete"],
        delete_ids: Sequence[str] = (),
        renamed_ids: Sequence[str] = (),
        deadline: Deadline | None = None,
    ) -> list[list[Violation]]:
        """`input: documents` の `validators[]` の行を、行ごとに文書をまとめて 1 回だけ起動する。"""
        positions = _batch_positions(target.source, documents, on)
        env: dict[str, str] | None = None
        if on == "delete":
            env = {VALIDATE_ON_ENV: "delete", DELETE_IDS_ENV: "\n".join(delete_ids)}
        elif renamed_ids:
            # 改名がある書き込み: 文書が無くなった改名前の ID を指定する
            env = {RENAMED_IDS_ENV: "\n".join(renamed_ids)}
        found: list[list[Violation]] = [[] for _ in documents]
        for validator_id, indexes in positions.items():
            # まとめての検査はキャッシュしない
            results, _ = self._run_batch(
                target, [documents[index] for index in indexes], validator_id, deadline, env=env
            )
            for index, violations in zip(indexes, results, strict=True):
                found[index].extend(violations)
        return found

    def _validate(
        self,
        target: Target,
        document: Document,
        validator_id: str,
        *,
        on: Literal["read", "write"],
        deadline: Deadline | None = None,
        stamps: ScriptStamps | None = None,
    ) -> list[Violation]:
        """`validators[]` の 1 行を通す（読み取りの結果は文書・行・スクリプト・参照する場所ごとにキャッシュする）。"""
        # 書き込みの検査はキャッシュしないため、キーを作らない
        key = (
            self._read_key(
                target, document, target.source.script("validators", validator_id), stamps=stamps
            )
            if on == "read"
            else None
        )
        if key is not None:
            with self._lock:
                cached = self._read_cache.get(key)
                if cached is not None:
                    self._read_cache.move_to_end(key)
            if cached is not None:
                return cached
        # `input: documents` の行は、要素 1 件の文書の並びで起動する（読み取りの時点）
        if target.source.script("validators", validator_id).input == "documents":
            results, ran = self._run_batch(target, [document], validator_id, deadline)
            found = results[0]
        else:
            found, ran = self.run_validator(target, document, validator_id, deadline)
        # 動かせなかった結果はキャッシュしない
        if key is not None and ran:
            with self._lock:
                self._read_cache[key] = found
                while len(self._read_cache) > VALIDATOR_ON_READ_CACHE:
                    self._read_cache.popitem(last=False)
        return found

    def _read_key(
        self,
        target: Target,
        document: Document,
        entry: ScriptEntry,
        *,
        stamps: ScriptStamps | None,
    ) -> _ReadKey:
        """読み取りの `validators[]` の結果をキャッシュするキーを作る。"""
        # 行の全ての項目（`run`・`on` など）が変われば別の結果にする
        entry_hash = value_hash(entry.model_dump())
        at = script_at(target)
        # クローン本体で config_commit があればスクリプトはその commit から取り出して動かすため commit で、
        # それ以外（ワークツリー・config_commit の無い配信元）は作業ツリーのスクリプトの状態で区別する
        script_state = at[1] if at is not None else _cached_stamp(target, entry, stamps)
        location = str(target.worktree) if target.worktree is not None else ""
        return (
            target.source.id,
            document.kind,
            entry.id,
            document.version,
            entry_hash,
            script_state,
            location,
        )

    def check_markdown(
        self,
        target: Target,
        document: Document,
        *,
        previous: YamlMapping | None,
        stopped: str | None = None,
        deadline: Deadline | None = None,
    ) -> MarkdownCheck:
        """書き込む文書の変えた Markdown の値を mdmark の点検に通す。"""
        schema = self.store.row_schema(target, document.kind)
        values = changed_markdown(document.data, previous, schema)
        # Markdown の値を変えていなければ mdmark を呼ばない
        if not values:
            return MarkdownCheck(violations=[], unchecked=[], stopped=stopped)
        with self.slots.hold(deadline):
            return check_markdown_values(
                values,
                cwd=target.base,
                timeout_sec=self.timeout_sec,
                stopped=stopped,
                deadline=deadline,
            )

    def clear(self) -> None:
        """読み取りの結果のキャッシュを捨てる。"""
        with self._lock:
            self._read_cache.clear()

    def retain_sources(self, kept: Collection[str]) -> None:
        """指定した配信元以外の読み取りの結果を捨てる。"""
        with self._lock:
            # キーの先頭は配信元の ID
            for key in [key for key in self._read_cache if key[0] not in kept]:
                del self._read_cache[key]


def _batch_positions(
    source: ServedSource, documents: Sequence[Document], on: Literal["write", "delete"]
) -> dict[str, list[int]]:
    """`input: documents` の検査の ID ごとに、まとめる文書の位置を並べる（種類の違う文書も同じ ID ならまとめる）。"""
    positions: dict[str, list[int]] = {}
    for position, document in enumerate(documents):
        table = source.table(document.kind)
        # SQLite の表の行は検査しない
        if table.sqlite is not None:
            continue
        for validator_id in table.validators:
            entry = source.script("validators", validator_id)
            if entry.input == "documents" and on in entry.on:
                positions.setdefault(validator_id, []).append(position)
    return positions


def _cached_stamp(target: Target, entry: ScriptEntry, stamps: ScriptStamps | None) -> str:
    """作業ツリーのスクリプトの状態を、`stamps` にあれば使い回し、無ければ作って入れる。"""
    use_git = target.source.is_git
    memo_key = (str(target.config_base), tuple(entry.run), use_git)
    # 同じ要求の中で作った状態がある: 走査し直さない
    if stamps is not None and memo_key in stamps:
        return stamps[memo_key]
    stamp = script_stamp(target.config_base, entry.run, use_git=use_git)
    if stamps is not None:
        stamps[memo_key] = stamp
    return stamp
