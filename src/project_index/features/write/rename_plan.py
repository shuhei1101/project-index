"""`rename` の操作の計画（改名後の ID とパス）と、改名した文書の内容・本文。"""

from __future__ import annotations

import posixpath
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.documents.field_paths import get_field
from project_index.features.documents.field_write import set_field
from project_index.features.documents.parse_build import (
    resolve_body_path,
)
from project_index.features.write.placement import (
    normalized_new_path,
)
from project_index.features.write.references import (
    renamed_path,
    rewrite_body_references,
    rewrite_references,
)
from project_index.shared.errors import (
    InvalidArgumentError,
    ValidationFailedError,
    Violation,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from project_index.features.documents.types import Document
    from project_index.features.sources.types import (
        DocumentTable,
    )
    from project_index.features.write.session import WriteSession
    from project_index.features.write.types import (
        ReferenceChange,
    )

from project_index.features.write.body import markdown_body
from project_index.features.write.operations import RenameOp, invalid_argument
from project_index.features.write.session import (
    content_for,
    finish_write,
    skip_columns,
    stamp_dates,
    writes_dates,
)


def _rename_invalid(rule: str, fix: str, path: str = "new_path") -> InvalidArgumentError:
    """改名の引数の誤り。"""
    return invalid_argument([Violation(path=path, rule=rule, fix=fix)])


@dataclass(frozen=True)
class RenamePlan:
    """改名の前後の ID とパス。"""

    old_id: str
    new_id: str
    # 1 ファイル 1 文書の YAML のパス（`records` の文書は管理用の YAML のパスのまま）
    file_path: str
    # パスが変わるときの（改名前のパス, 改名後のパス）
    moved: tuple[str, str] | None


def _plan_body_move(
    session: WriteSession, operation: RenameOp, table: DocumentTable, existing: Document
) -> tuple[str, str] | None:
    """`body_file` の文書の本文のファイルの移し先を確かめ、（改名前, 改名後）を返す。"""
    if operation.new_path is None or existing.body_path is None:
        return None
    new_path = posixpath.normpath(operation.new_path)
    relative = posixpath.relpath(new_path, posixpath.dirname(existing.path) or ".")
    if resolve_body_path(existing.path, relative) != new_path:
        rule = f"new_path（{operation.new_path}）が配信元の外を指します"
        raise _rename_invalid(
            rule,
            "配信元の直下からのパスを指定してください",
        )
    if new_path == existing.body_path:
        return None
    if session.body_exists(new_path):
        rule = f"new_path（{new_path}）は既にあります"
        raise _rename_invalid(rule, "別のパスを指定してください")
    return existing.body_path, new_path


def _plan_file_move(
    session: WriteSession, operation: RenameOp, table: DocumentTable, existing: Document
) -> tuple[str, str] | None:
    """1 ファイル 1 文書の YAML の移し先を確かめ、（改名前, 改名後）を返す。"""
    if operation.new_path is not None:
        # `**` で始まる `paths` は配信元の外を指すパスにも当たるため、照合より先に断る
        new_path = normalized_new_path(operation.new_path)
    elif operation.new_id is not None:
        new_path = renamed_path(existing.path, old_id=existing.id, new_id=operation.new_id)
        if new_path is None:
            return None
    else:
        return None
    if new_path == existing.path:
        return None
    if not table.matches(new_path):
        rule = f"new_path（{new_path}）が {table.id} の paths に該当しないか exclude に該当します"
        raise _rename_invalid(
            rule,
            f"{table.id} の documents[].paths に該当するパスを指定してください",
        )
    if session.exists(new_path):
        rule = f"new_path（{new_path}）は既にあります"
        raise _rename_invalid(rule, "別のパスを指定してください")
    return existing.path, new_path


def _id_exists(new_id: str) -> ValidationFailedError:
    """改名後の ID が既にある文書と重なる違反。"""
    return ValidationFailedError(
        message="検査に通らない操作があります: 1 件",
        violations=[
            Violation(path="new_id", rule=f"{new_id} は既にあります", fix="別の ID にしてください")
        ],
    )


def _renamed_id(
    session: WriteSession,
    operation: RenameOp,
    existing: Document,
    *,
    has_id: bool,
    moved: tuple[str, str] | None,
) -> str:
    """改名後の ID（ID の列の値を持つ文書は `new_id`、ID がパスの文書は改名後のパス）。"""
    if has_id:
        new_id = operation.new_id or existing.id
    else:
        new_id = existing.id if moved is None else moved[1]
    if new_id != existing.id and new_id in session.docs:
        raise _id_exists(new_id)
    return new_id


def plan_rename(
    session: WriteSession, operation: RenameOp, table: DocumentTable, existing: Document
) -> RenamePlan:
    """改名の前後の ID とパスを決める（引数の誤りは `InvalidArgumentError`）。"""
    id_column = table.column("id")
    has_id = get_field(existing.data, id_column) is not None
    if operation.new_id is not None and not has_id:
        rule = f"{existing.id} は ID がパスの文書のため new_id を受けません"
        raise _rename_invalid(
            rule,
            "new_path で改名してください",
            path="new_id",
        )
    # ID の重なりは、移し先のファイルの重なりより先に ID の違反として返す
    if operation.new_id not in (None, existing.id) and operation.new_id in session.docs:
        raise _id_exists(operation.new_id)
    if table.records is not None and table.body_file is None and operation.new_path is not None:
        rule = f"{table.id} は本文のファイル（body_file）を持たないため new_path を受けません"
        raise _rename_invalid(
            rule,
            "new_path を除いてください",
        )
    if (
        table.body_file is not None
        and existing.body_path is None
        and operation.new_path is not None
    ):
        rule = f"{existing.id} は本文のファイルを持たないため new_path を受けません"
        raise _rename_invalid(rule, "new_path を除いてください")
    if table.records is not None:
        moved = _plan_body_move(session, operation, table, existing)
        file_path = existing.path
    else:
        moved = _plan_file_move(session, operation, table, existing)
        file_path = existing.path if moved is None else moved[1]
    new_id = _renamed_id(session, operation, existing, has_id=has_id, moved=moved)
    return RenamePlan(old_id=existing.id, new_id=new_id, file_path=file_path, moved=moved)


def renamed_content(
    session: WriteSession,
    table: DocumentTable,
    existing: Document,
    plan: RenamePlan,
    now: datetime,
) -> str:
    """改名した文書の新しい内容（ID・本文のファイルの列・自分を指す参照を書き換えたもの）。"""
    text = session.text(existing.path)
    current, container = content_for(table, text, existing, existing.path)
    id_column = table.column("id")
    if get_field(current, id_column) is not None and plan.new_id != plan.old_id:
        set_field(current, id_column, plan.new_id)
    if table.body_file is not None and plan.moved is not None:
        relative = posixpath.relpath(plan.moved[1], posixpath.dirname(existing.path) or ".")
        set_field(current, table.body_file, relative)
    # 改名した文書の中の、自分を指す参照（パスは解き直さない）
    rewrite_references(
        current,
        related_column=table.column("related"),
        old_id=plan.old_id,
        new_id=plan.new_id,
        moved=None,
        base_dir=posixpath.dirname(existing.path),
        skip=skip_columns(table),
    )
    if writes_dates(session, table):
        stamp_dates(current, "update", now, None)
    return finish_write(table, current, container, existing, text)


def rewritten_body(
    session: WriteSession, document: Document, plan: RenamePlan, seen: set[str]
) -> tuple[dict[str, str], list[ReferenceChange]] | None:
    """参照元の本文のファイルの旧 ID・旧パスを指すリンクを書き換え、新しい本文と箇所を返す。"""
    path = markdown_body(document, seen)
    current = None if path is None else session.read_body(path)
    if path is None or current is None:
        return None
    body, changes = rewrite_body_references(
        current,
        old_id=plan.old_id,
        new_id=plan.new_id,
        moved=plan.moved,
        base_dir=posixpath.dirname(path),
    )
    return ({path: body}, changes) if changes else None


def rename_needles(plan: RenamePlan) -> list[str]:
    """参照元の候補を絞る文字列（改名前の ID と、パスが変わるときの改名前のファイル名）を返す。"""
    needles = [plan.old_id]
    if plan.moved is not None:
        name = posixpath.basename(plan.moved[0])
        needles += [name, urllib.parse.quote(name)]
    return needles


def mentions(text: str | None, needles: Sequence[str]) -> bool:
    """文字列がどれかの候補の文字列を含むか。"""
    return text is not None and any(needle in text for needle in needles)
