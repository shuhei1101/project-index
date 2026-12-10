"""本文のファイルの確認と、作る・書き換える本文のファイルの決定。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from project_index.features.documents.fields import (
    get_field,
)
from project_index.features.documents.loader import (
    lacks_body_file,
    resolve_body_path,
)
from project_index.features.write.apply import (
    BODY_KEY,
    apply_body,
)
from project_index.shared.errors import (
    ValidationFailedError,
    Violation,
)

if TYPE_CHECKING:
    from project_index.features.documents.types import Document
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.write.session import WriteSession
    from project_index.shared.json_types import YamlMapping

from project_index.features.write.operations import (
    CreateOp,
    ReplaceOp,
    UpdateOp,
    invalid_argument,
)
from project_index.features.write.owners import file_owner, non_document_owner

# 本文を書ける操作（`create`・`update`・`replace`）
type _BodyOp = CreateOp | UpdateOp | ReplaceOp


def _body_paths(operation: _BodyOp) -> list[str]:
    """操作が `@body` を指す箇所の、違反の項目のパスを返す。"""
    item, given = _given(operation)
    paths = [f"{item}.{BODY_KEY}"] if BODY_KEY in given else []
    if isinstance(operation, UpdateOp):
        paths += [
            f"text_edits[{n}].field"
            for n, edit in enumerate(operation.text_edits)
            if edit.field == BODY_KEY
        ]
    return paths


def check_body(
    operation: CreateOp | UpdateOp | ReplaceOp, table: DocumentTable, existing: Document | None
) -> None:
    """`@body` を受け付ける操作かと、`body_file` の列の値を変えないかを確かめる。"""
    violations = _misplaced_body(operation)
    if table.body_file is None:
        violations.extend(
            Violation(
                path=path,
                rule=f"{table.id} は本文のファイル（body_file）を持たないため {BODY_KEY} を受けません",
                fix=f"{BODY_KEY} を除いてください",
            )
            for path in _body_paths(operation)
        )
    elif isinstance(operation, CreateOp):
        violations.extend(_one_sided_body(operation, table, "data", operation.data or {}))
    elif existing is not None and existing.body_path is None:
        # 本文のファイルを持たない要素: 列の値と本文を同時に渡したときだけ本文のファイルを作る
        item, given = _given(operation)
        violations.extend(_one_sided_body(operation, table, item, given))
        violations.extend(
            Violation(
                path=path,
                rule=f"{existing.id} は本文のファイルを持たないため {BODY_KEY} を一部だけ書き換えられません",
                fix=f"本文を作るときは set に {table.body_file} と {BODY_KEY} を指定してください",
            )
            for path in _body_paths(operation)
            if path.startswith("text_edits[")
        )
    elif existing is not None:
        violations.extend(_moved_body(operation, table.body_file, existing))
    if violations:
        raise invalid_argument(violations)


def _given(operation: _BodyOp) -> tuple[str, YamlMapping]:
    """`update` は `set`、`create`・`replace` は `data` の (項目名, 値)。"""
    if isinstance(operation, UpdateOp):
        return "set", operation.set
    return "data", operation.data or {}


_ABSENT = object()


def _column_value(operation: _BodyOp, column: str) -> tuple[bool, object]:
    """操作が `body_file` の列を持つかと、その値を返す。

    `update` の `set` は項目のパス（`meta.path`）をキーに持つため、キーの一致で引く。
    `create`・`replace` の `data` は入れ子の辞書のため、項目のパスをたどって引く。
    """
    if isinstance(operation, UpdateOp):
        return column in operation.set, operation.set.get(column)
    value = get_field(operation.data or {}, column, default=_ABSENT)
    return value is not _ABSENT, None if value is _ABSENT else value


def _has_body_path(operation: _BodyOp, column: str) -> bool:
    """操作が `body_file` の列に、本文のファイルのパスになりうる値（`None`・空の文字列でない）を持つか。"""
    if isinstance(operation, UpdateOp):
        value = operation.set.get(column)
        return value is not None and value != ""
    # `data` は読み込みと同じ判定（『本文のファイルを持たない要素の判定』）
    return not lacks_body_file(operation.data or {}, column)


def _one_sided_body(
    operation: _BodyOp, table: DocumentTable, item: str, given: YamlMapping
) -> list[Violation]:
    """`body_file` の列の値と `@body` の片方だけを渡したときの違反（両方とも無ければ本文なし）。"""
    column = table.body_file or ""
    has_column = _has_body_path(operation, column)
    has_body = BODY_KEY in given
    # 本文だけ: 本文のファイルのパスが決まらない
    if has_body and not has_column:
        return [
            Violation(
                path=f"{item}.{column}",
                rule=f"{BODY_KEY} を書くには本文のファイルのパス（{column}）が要ります",
                fix=f"{item} に {column} を加えるか、{BODY_KEY} を除いてください",
            )
        ]
    # 列の値だけ: 指すファイルの有無で決まるため、本文のファイルのパスを解く `create_body` で確かめる
    return []


def _misplaced_body(operation: _BodyOp) -> list[Violation]:
    """`unset`・`add_to`・`remove_from` に渡した `@body` の違反。"""
    violations: list[Violation] = []
    if not isinstance(operation, UpdateOp):
        return violations
    if BODY_KEY in operation.unset:
        violations.append(
            Violation(path="unset", rule=f"{BODY_KEY} は消せません", fix="unset から除いてください")
        )
    violations.extend(
        Violation(
            path=f"{item}.{BODY_KEY}",
            rule=f"{BODY_KEY} は配列の項目ではありません",
            fix=f"本文は set.{BODY_KEY} か text_edits で書いてください",
        )
        for item, given in (("add_to", operation.add_to), ("remove_from", operation.remove_from))
        if BODY_KEY in given
    )
    return violations


def _missing_body(operation: _BodyOp, table: DocumentTable, body_path: str) -> Violation:
    """本文のファイルのパスだけを渡し、指すファイルが無いときの違反。"""
    item, _ = _given(operation)
    return Violation(
        path=f"{item}.{BODY_KEY}",
        rule=f"{table.id} の本文のファイル {body_path} が無く、作成する本文（{BODY_KEY}）もありません",
        fix=f"{item} に {BODY_KEY} を加えるか、先に本文のファイルを作成してください",
    )


def _moved_body(operation: _BodyOp, column: str, existing: Document) -> list[Violation]:
    """`update`・`replace` で `body_file` の列の値を変える（除くことを含む）ときの違反。"""
    item, _ = _given(operation)
    present, value = _column_value(operation, column)
    current = get_field(existing.data, column)
    # `unset` で列を除く: 本文のファイルを外す操作は無い
    if isinstance(operation, UpdateOp) and column in operation.unset:
        return [
            Violation(
                path=f"unset.{column}",
                rule=f"{column}（本文のファイルのパス）は除けません",
                fix=f"unset から {column} を除いてください",
            )
        ]
    # `replace` の data に列が無い: 置き換えで列が無くなる
    if isinstance(operation, ReplaceOp) and not present:
        return [
            Violation(
                path=f"data.{column}",
                rule=f"{column}（本文のファイルのパス）は除けません",
                fix=f"data に今の値（{current}）の {column} を加えてください",
            )
        ]
    if not present or value == current:
        return []
    return [
        Violation(
            path=f"{item}.{column}",
            rule=f"{column}（本文のファイルのパス）は変えられません",
            fix=f"{column} を除くか、今の値（{current}）にしてください",
        )
    ]


def create_body(
    session: WriteSession,
    operation: CreateOp | UpdateOp | ReplaceOp,
    table: DocumentTable,
    path: str,
    index: int,
) -> dict[str, str]:
    """`create` の本文のファイルのパスを解き、(パス → 本文) を返す（作れなければ違反）。

    `@body` が無く既にあるファイルを指すときは、そのファイルを本文のファイルとして取り込み、空を返す。
    """
    column = table.body_file
    if column is None:
        return {}
    _, given = _given(operation)
    has_body = BODY_KEY in given
    # 列の値も本文も無い: 本文のファイルを持たない要素のまま
    if not _has_body_path(operation, column) and not has_body:
        return {}
    _, value = _column_value(operation, column)
    body_path = resolve_body_path(path, value)
    # 配信元の外: 作ることも取り込むこともできない
    if body_path is None:
        raise _body_file_error(
            column,
            f"本文のファイルのパス（{value}）が配信元の外を指します",
            f"{column} に、管理用の YAML のフォルダからの相対で、配信元の中の新しいファイルのパスを指定してください",
        )
    exists = session.body_exists(body_path)
    # 本文あり: 新しいファイルを作る。既にあるファイルは上書きしない
    if has_body:
        if exists:
            raise _body_file_error(
                column,
                f"本文のファイル {body_path} は既にあります",
                f"既にあるファイルを本文のファイルにするなら {BODY_KEY} を除き、"
                f"本文を記載するなら {column} を新しいファイルのパスにしてください",
            )
        body = apply_body(None, operation, index=index)
        if body is None:
            msg = "本文のファイルを作る操作に本文がありません"
            raise RuntimeError(msg)
        return {body_path: body}
    # 本文なしで無いファイル: 作る中身が無い
    if not exists:
        raise invalid_argument([_missing_body(operation, table, body_path)])
    # 本文なしで既にあるファイル: ほかの文書のファイルでも配信元の文書でないファイルでもなければ、書き換えずに取り込む
    owner = file_owner(session, body_path) or non_document_owner(session.target.source, body_path)
    if owner is not None:
        raise _body_file_error(
            column,
            f"本文のファイル {body_path} は{owner}です",
            f"{column} に、配信元の文書のファイル・設定・スクリプト・除外したファイル・"
            "スキーマのどれでもないパスを指定してください",
        )
    return {}


def _body_file_error(column: str, rule: str, fix: str) -> ValidationFailedError:
    """`body_file` の列の違反 1 件の `ValidationFailedError`。"""
    return ValidationFailedError(
        message="検査に通らない操作があります: 1 件",
        violations=[Violation(path=column, rule=rule, fix=fix)],
    )


def markdown_body(document: Document, seen: set[str]) -> str | None:
    """書き換える本文のファイルのパス（拡張子が `.md` で、同じ操作でまだ扱っていないもの）。"""
    path = document.body_path
    if path is None or not path.endswith(".md") or path in seen:
        return None
    seen.add(path)
    return path
