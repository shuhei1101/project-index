"""端末の設定の API からの端末の設定の保存と、1 行ずつの追加・変更・削除。"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from pydantic import ValidationError

from project_index.features.settings.query import (
    load_terminal_config,
    read_settings_file,
    validate_terminal_config,
)
from project_index.features.settings.types import (
    SettingsVersionMismatchError,
    SourceAddResult,
    SourceDirectCommit,
    SourceEntry,
    SourcePatch,
    SourceRowNotFoundError,
    SourceScope,
    SourceWriteResult,
    TerminalConfig,
    TerminalConfigInvalidError,
)
from project_index.shared.errors import Violation
from project_index.shared.files import replace_file
from project_index.shared.settings import load_settings
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from ruamel.yaml.comments import CommentedMap

    from project_index.features.settings.types import SourceIdOf, SourceStatus
    from project_index.shared.json_types import YamlObject

logger = logging.getLogger(__name__)


def _to_yaml_row(entry: SourceEntry) -> YamlObject:
    """既定値と同じキーを書かない `sources[]` の 1 行にする。"""
    row: YamlObject = {}
    if entry.id is not None:
        row["id"] = entry.id
    row["config"] = list(entry.config)
    if not entry.enabled:
        row["enabled"] = False
    if not entry.outside_read:
        row["outside_read"] = False
    if entry.storage is not None:
        row["storage"] = {"type": entry.storage.type}
    scope: YamlObject = {}
    if entry.scope.read:
        scope["read"] = list(entry.scope.read)
    if entry.scope.write is not None:
        scope["write"] = list(entry.scope.write)
    if scope:
        row["scope"] = scope
    # direct_commit は全て空なら書かない
    direct_commit = _direct_commit_row(entry.direct_commit)
    if direct_commit:
        row["direct_commit"] = direct_commit
    return row


def _direct_commit_row(direct_commit: SourceDirectCommit) -> YamlObject:
    """`direct_commit` の空でない `scope`・`kinds`・`write_api_kinds` と真の `write_api_config` だけを持つ辞書にする。"""
    row: YamlObject = {}
    if direct_commit.scope:
        row["scope"] = list(direct_commit.scope)
    if direct_commit.kinds:
        row["kinds"] = {kind: list(globs) for kind, globs in direct_commit.kinds.items()}
    if direct_commit.write_api_kinds:
        row["write_api_kinds"] = list(direct_commit.write_api_kinds)
    if direct_commit.write_api_config:
        row["write_api_config"] = True
    if direct_commit.on_conflict is not None:
        row["on_conflict"] = {"command": list(direct_commit.on_conflict.command)}
    return row


def _reject_on_conflict(direct_commit: SourceDirectCommit | None, key: str, path: Path) -> None:
    """端末の設定の API で衝突したときのスクリプトの指定を送られたら、ファイルを書かずに断る。"""
    if direct_commit is None or "on_conflict" not in direct_commit.model_fields_set:
        return
    violation_path = f"{key}.direct_commit.on_conflict"
    raise TerminalConfigInvalidError(
        file=path,
        message=f"{violation_path}: 端末の設定の API からは送信できないキーです",
        violations=[
            Violation(
                path=violation_path,
                rule="端末の設定の API からは送信できないキーです",
                fix="衝突したときのスクリプトは端末の設定のファイルに直接記載してください",
            )
        ],
    )


def _current_entries(document: object, source_id_of: SourceIdOf) -> dict[str, SourceEntry]:
    """ファイルの `sources` の行を、配信元の ID ごとに引ける形にする（読めない行・ID が求まらない行は除く）。"""
    rows = cast("Mapping[str, list[object] | None]", document).get("sources") or []
    current: dict[str, SourceEntry] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        # スキーマに通らない行は、送られた行で置き換えれば直るため探す対象から除く
        try:
            entry = SourceEntry.model_validate(json.loads(json.dumps(row)))
        except ValidationError:
            continue
        source_id = source_id_of(entry)
        if source_id is not None:
            current.setdefault(source_id, entry)
    return current


def _fill_unsent(
    entry: SourceEntry, current: Mapping[str, SourceEntry], source_id_of: SourceIdOf
) -> SourceEntry:
    """行に含めなかったキーを、ファイルの同じ配信元の行の値で埋める。"""
    source_id = source_id_of(entry)
    found = current.get(source_id) if source_id is not None else None
    if found is None:
        return entry
    sent = entry.model_fields_set
    updates: dict[str, object] = {
        key: getattr(found, key)
        for key in ("enabled", "outside_read", "storage")
        if key not in sent
    }
    # scope は read・write を別々に、送られたかで決める
    scope_sent = entry.scope.model_fields_set if "scope" in sent else set[str]()
    updates["scope"] = SourceScope(
        read=entry.scope.read if "read" in scope_sent else found.scope.read,
        write=entry.scope.write if "write" in scope_sent else found.scope.write,
    )
    # direct_commit も scope・kinds を別々に、送られたかで決める
    direct_sent = entry.direct_commit.model_fields_set if "direct_commit" in sent else set[str]()
    updates["direct_commit"] = _merge_direct_commit(
        found.direct_commit, entry.direct_commit, direct_sent
    )
    return entry.model_copy(update=updates)


def _merge_direct_commit(
    current: SourceDirectCommit, sent: SourceDirectCommit, sent_keys: set[str]
) -> SourceDirectCommit:
    """送られた direct_commit のキーだけを今の値に重ねる。"""
    return SourceDirectCommit(
        scope=sent.scope if "scope" in sent_keys else current.scope,
        kinds=sent.kinds if "kinds" in sent_keys else current.kinds,
        write_api_kinds=(
            sent.write_api_kinds if "write_api_kinds" in sent_keys else current.write_api_kinds
        ),
        write_api_config=(
            sent.write_api_config if "write_api_config" in sent_keys else current.write_api_config
        ),
        # 衝突したときのスクリプトは端末の設定の API から変えられないため、常にファイルの値を残す
        on_conflict=current.on_conflict,
    )


def _validate_or_raise(document: object, path: Path) -> None:
    """書き換えた端末の設定を検証し、違反があれば `TerminalConfigInvalidError` を送る。"""
    plain = json.loads(json.dumps(document, default=str))
    violations = validate_terminal_config(plain)
    if violations:
        raise TerminalConfigInvalidError(
            file=path,
            message=f"{path}: 端末の設定に違反が {len(violations)} 件あります",
            violations=violations,
        )


def _check_version(current: str, expected: str) -> None:
    """要求の内容のバージョンを今の内容のバージョンと照合し、違えば断る。"""
    if expected != current:
        raise SettingsVersionMismatchError(
            message=f"端末の設定が取得した後に書き換えられています（今の内容のバージョン: {current}）",
            next_steps=["端末の設定の配信元を取得し直してから、もう一度書き換えてください"],
            current=current,
        )


def _find_row(
    rows: Sequence[object], source_id: str, source_id_of: SourceIdOf
) -> tuple[int, SourceEntry]:
    """配信元の ID が `source_id` の最初の行の位置と行を返す（読めない行は探す対象から除く）。"""
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        try:
            entry = SourceEntry.model_validate(json.loads(json.dumps(row)))
        except ValidationError:
            continue
        if source_id_of(entry) == source_id:
            return index, entry
    raise SourceRowNotFoundError(
        message=f"端末の設定に {source_id} の行がありません",
        next_steps=["端末の設定の配信元を取得し、行の ID を確かめてください"],
        source_id=source_id,
    )


def _apply_patch(entry: SourceEntry, patch: SourcePatch) -> SourceEntry:
    """行に、変更で送ったキーだけを重ねる。"""
    sent = patch.model_fields_set
    updates: dict[str, object] = {
        key: getattr(patch, key)
        for key in ("config", "enabled", "outside_read", "storage")
        if key in sent
    }
    # scope は read・write を別々に、送られたかで決める
    if "scope" in sent and patch.scope is not None:
        scope_sent = patch.scope.model_fields_set
        updates["scope"] = SourceScope(
            read=patch.scope.read if "read" in scope_sent else entry.scope.read,
            write=patch.scope.write if "write" in scope_sent else entry.scope.write,
        )
    # direct_commit も scope・kinds を別々に、送られたかで決める
    if "direct_commit" in sent and patch.direct_commit is not None:
        updates["direct_commit"] = _merge_direct_commit(
            entry.direct_commit, patch.direct_commit, patch.direct_commit.model_fields_set
        )
    return entry.model_copy(update=updates)


def _write_and_reload(
    document: CommentedMap,
    path: Path,
    reload: Callable[[TerminalConfig], list[SourceStatus]],
    *,
    original: str,
) -> SourceWriteResult:
    """書き換えた端末の設定を書き、再読み込みして配信元の状態と書いた後の内容のバージョンを返す。"""
    # 書き換える前の本文の配列の字下げで書く
    replace_file(path, dump_roundtrip(document, original=original))
    text, version = read_settings_file(path)
    statuses = reload(load_terminal_config(path, settings=load_settings(), text=text))
    return SourceWriteResult(statuses=statuses, version=version)


def save_sources(
    sources: Sequence[SourceEntry],
    *,
    expected_version: str,
    path: Path,
    reload: Callable[[TerminalConfig], list[SourceStatus]],
    lock: threading.Lock,
    source_id_of: SourceIdOf,
) -> SourceWriteResult:
    """`settings.yaml` の `sources` だけを書き換え、検証に通ったら書いて配信元を再読み込みする。"""
    with lock:
        # 取得した後に書き換えられていないかを照合する
        text, current = read_settings_file(path)
        _check_version(current, expected_version)
        for number, entry in enumerate(sources):
            if "direct_commit" in entry.model_fields_set:
                _reject_on_conflict(entry.direct_commit, f"sources[{number}]", path)
        # sources だけを送られた行に置き換える（他のキーとコメントは保つ）
        document = load_roundtrip(text, file=str(path))
        # 送られなかったキーは、ファイルの同じ配信元の行の今の値で埋める
        current = _current_entries(document, source_id_of)
        filled = [_fill_unsent(entry, current, source_id_of) for entry in sources]
        document["sources"] = [_to_yaml_row(entry) for entry in filled]
        # 置き換えた後を検証し、違反があれば書かない
        _validate_or_raise(document, path)
        result = _write_and_reload(document, path, reload, original=text)
        logger.info("端末の設定の sources を保存した（%s・%s 行）", path, len(sources))
        return result


def add_source(
    source: SourceEntry,
    *,
    expected_version: str,
    path: Path,
    reload: Callable[[TerminalConfig], list[SourceStatus]],
    lock: threading.Lock,
    source_id_of: SourceIdOf,
) -> SourceAddResult:
    """同じ id の行が無ければ `sources` の末尾に 1 行追加して再読み込みし、あれば内容が同じかを返す。"""
    with lock:
        # 取得した後に書き換えられていないかを、同じ id の行の確認より前に照合する
        text, current_version = read_settings_file(path)
        _check_version(current_version, expected_version)
        if "direct_commit" in source.model_fields_set:
            _reject_on_conflict(source.direct_commit, "source", path)
        document = load_roundtrip(text, file=str(path))
        current_rows = cast("Mapping[str, list[object] | None]", document).get("sources")
        rows: list[object] = list(current_rows or [])
        row = _to_yaml_row(source)
        # 同じ実効の id（`id`、無ければ設定の `name`）の行がある: 既定値を書かない形にそろえて比べ、ファイルは書かない
        source_id = source_id_of(source)
        if source_id is not None:
            for existing in rows:
                if not isinstance(existing, Mapping):
                    continue
                current = SourceEntry.model_validate(json.loads(json.dumps(existing)))
                if source_id_of(current) == source_id:
                    return SourceAddResult(
                        result="exists", same=_to_yaml_row(current) == row, version=current_version
                    )
        document["sources"] = [*rows, row]
        # 加えた後を検証し、違反があれば書かない
        _validate_or_raise(document, path)
        written = _write_and_reload(document, path, reload, original=text)
        logger.info("端末の設定の sources に 1 行追加した（%s・%s）", path, source.id)
        return SourceAddResult(result="added", statuses=written.statuses, version=written.version)


def patch_source(
    source_id: str,
    patch: SourcePatch,
    *,
    expected_version: str,
    path: Path,
    reload: Callable[[TerminalConfig], list[SourceStatus]],
    lock: threading.Lock,
    source_id_of: SourceIdOf,
) -> SourceWriteResult:
    """指した 1 行に送ったキーだけを重ねて `settings.yaml` を書き換え、変わった行の配信元を再読み込みする。"""
    with lock:
        # 取得した後に書き換えられていないかを、行の検索より前に照合する
        text, current = read_settings_file(path)
        _check_version(current, expected_version)
        document = load_roundtrip(text, file=str(path))
        rows: list[object] = list(
            cast("Mapping[str, list[object] | None]", document).get("sources") or []
        )
        # 衝突したときのスクリプトの指定の変更は、行を探す前に断る
        _reject_on_conflict(patch.direct_commit, "source", path)
        index, entry = _find_row(rows, source_id, source_id_of)
        patched = _apply_patch(entry, patch)
        # id を省いた行の配信元の ID が変わる: 再読み込みする配信元が 1 つに決まらないため断る
        if entry.id is None:
            new_id = source_id_of(patched)
            if new_id != source_id:
                raise TerminalConfigInvalidError(
                    file=path,
                    message=f"source.config: 配信元の ID が {source_id} から {new_id} に変わります",
                    violations=[
                        Violation(
                            path="source.config",
                            rule=f"配信元の ID が {source_id} から {new_id} に変わります",
                            fix="1 行の削除と追加で差し替えてください",
                        )
                    ],
                )
        rows[index] = _to_yaml_row(patched)
        document["sources"] = rows
        # 置き換えた後を検証し、違反があれば書かない
        _validate_or_raise(document, path)
        result = _write_and_reload(document, path, reload, original=text)
        logger.info("端末の設定の sources の 1 行を変更した（%s・%s）", path, source_id)
        return result


def delete_source(
    source_id: str,
    *,
    expected_version: str,
    path: Path,
    reload: Callable[[TerminalConfig], list[SourceStatus]],
    lock: threading.Lock,
    source_id_of: SourceIdOf,
) -> SourceWriteResult:
    """指した 1 行だけを `settings.yaml` の `sources` から削除し、その配信元を配信から除外する。"""
    with lock:
        # 取得した後に書き換えられていないかを、行の検索より前に照合する
        text, current = read_settings_file(path)
        _check_version(current, expected_version)
        document = load_roundtrip(text, file=str(path))
        rows: list[object] = list(
            cast("Mapping[str, list[object] | None]", document).get("sources") or []
        )
        index, _ = _find_row(rows, source_id, source_id_of)
        del rows[index]
        document["sources"] = rows
        # 削除した後を検証し、違反があれば書かない
        _validate_or_raise(document, path)
        result = _write_and_reload(document, path, reload, original=text)
        logger.info("端末の設定の sources から 1 行削除した（%s・%s）", path, source_id)
        return result
