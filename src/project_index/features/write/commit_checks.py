"""直コミットで書き換わる文書の本文・秘密の確認と、書いたファイルの集計。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from project_index.features.documents.types import Document
from project_index.features.write.direct_commit import (
    DIRECT_COMMIT_MARGIN_SEC,
    DIRECT_COMMIT_PUSH_SEC,
)
from project_index.features.write.secrets import secret_findings
from project_index.shared.child_process import ScriptError, run_script
from project_index.shared.commit_errors import DirectCommitGeneratorError
from project_index.shared.errors import Violation
from project_index.shared.timeouts import timeout_limit

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.sources.types import (
        DirectCommitConfig,
        DocumentTable,
    )
    from project_index.features.write.commit_plan import CommitPlan
    from project_index.features.write.delete_apply import DeletedDocuments
    from project_index.features.write.dispatch import AppliedOperations
    from project_index.features.write.session import WriteSession
    from project_index.features.write.types import (
        DeleteRequest,
    )
    from project_index.shared.deadline import CallLimits


@dataclass(frozen=True)
class BodyChange:
    """変更を適用する前と後の文書と、消す文書の ID。"""

    before: Mapping[str, Document]
    after: Mapping[str, Document]
    deleted: frozenset[str] = frozenset()


def _body_file(document: Document | None) -> tuple[str, str] | None:
    """文書の本文のファイルのパスと本文（本文のファイルを持たなければ `None`）。"""
    if document is None or document.body_path is None:
        return None
    return document.body_path, document.body


def _body_kept_by_other(doc_id: str, body: tuple[str, str], change: BodyChange) -> bool:
    """消す文書の本文のファイルを、残るほかの文書が指すか（指すなら本文のファイルは削除しない）。"""
    return any(
        other_id != doc_id and other_id not in change.deleted and other.body_path == body[0]
        for other_id, other in change.after.items()
    )


def body_violations(
    index: int,
    doc_id: str,
    kind: str,
    change: BodyChange,
    settings: DirectCommitConfig | None,
) -> list[Violation]:
    """本文の直コミットを断る種類で、本文のファイルが書き換わる・作られる・移る・消える違反。"""
    if settings is None or kind not in settings.metadata_only_kinds:
        return []
    old = _body_file(change.before.get(doc_id))
    new = None if doc_id in change.deleted else _body_file(change.after.get(doc_id))
    if old == new:
        return []
    # 消す文書の本文のファイルを、残るほかの文書が指すときは本文のファイルが残る
    if new is None and old is not None and _body_kept_by_other(doc_id, old, change):
        return []
    return [
        Violation(
            path="@body",
            rule=f"種類 {kind} は本文の直コミットを断っている",
            fix="本文を変えずにメタデータの列だけを書き換えるか、作業 PR で書き込んでください",
            index=index,
            doc=doc_id,
        )
    ]


def secret_violations(
    index: int, doc_id: str, before: Mapping[str, Document], after: Mapping[str, Document]
) -> list[Violation]:
    """書き換わった文書の値と本文の追加の行から、秘密の値の書式に該当する箇所を違反にする。"""
    new = after.get(doc_id)
    # 消す文書は値を書き込まないので照合しない
    if new is None:
        return []
    old = before.get(doc_id)
    findings = secret_findings(
        old.data if old is not None else None,
        new.data,
        body_before=old.body if old is not None and old.body_path else None,
        body_after=new.body if new.body_path else None,
    )
    return [
        Violation(
            path=finding.path,
            rule=f"秘密の値（{finding.kind}）を含む",
            fix="値を取り除いてから再実行してください",
            index=index,
            doc=doc_id,
        )
        for finding in findings
    ]


def written_documents(
    applied: AppliedOperations, before: Mapping[str, Document]
) -> tuple[list[tuple[int, str, str]], dict[str, Document]]:
    """書き換わる文書の（添字・ID・種類）と、改名の前の ID で引いた書き込む前の文書を返す。"""
    changed = [
        (item.index, item.id, table.id)
        for item, table in zip(applied.results, applied.tables, strict=True)
        if item.id
    ]
    renamed = {item.id: item.renamed_from for item in applied.results if item.renamed_from}
    previous = {
        doc_id: before[renamed.get(doc_id) or doc_id]
        for _, doc_id, _ in changed
        if (renamed.get(doc_id) or doc_id) in before
    }
    return changed, previous


def deleted_documents(
    request: DeleteRequest, deleted: DeletedDocuments, session: WriteSession
) -> list[tuple[int, str, str]]:
    """消す文書と参照を外す文書の（`targets` の添字・ID・種類）を返す。"""
    index_of = {item.id: index for index, item in enumerate(request.targets)}
    changed = [(index_of[document.id], document.id, document.kind) for document in deleted.accepted]
    # 参照を外す文書は、外す原因になった消す文書の添字を付ける
    changed.extend(
        (min(index_of[doc_id] for doc_id in removed), referrer_id, session.docs[referrer_id].kind)
        for referrer_id, removed in deleted.unlink_plan.items()
    )
    return changed


def pending_paths(session: WriteSession, plan: CommitPlan) -> list[str]:
    """書く予定のファイル（本文のファイル・消すファイルを含む）の、ワークツリーの直下からのパス。"""
    return [
        (session.target.base / path).relative_to(plan.worktree).as_posix()
        for path in [*session.bodies, *session.pending]
    ]


def _generator_limit(timeout_sec: float, limits: CallLimits) -> tuple[float, str]:
    """プッシュと戻しの時間を残した、生成に使える時間と、原因の設定のキーを求める。"""
    available = limits.respond_by.remaining() - DIRECT_COMMIT_PUSH_SEC - DIRECT_COMMIT_MARGIN_SEC
    # 応答の上限までの時間のほうが短い: 時間切れの原因を応答の上限にする
    if available < timeout_sec:
        return available, limits.respond_by.key
    return timeout_sec, timeout_limit("script_sec")[1]


def run_commit_generators(
    target: Target,
    tables: list[DocumentTable],
    paths: list[Path],
    timeout_sec: float,
    limits: CallLimits,
) -> None:
    """直コミットの `after_write` の生成を動かし、動かせない・失敗したら送る。"""
    done: set[str] = set()
    for table in tables:
        for generator_id in table.after_write:
            if generator_id in done:
                continue
            done.add(generator_id)
            # プッシュと戻しの時間を残した、生成に使える時間
            limit, key = _generator_limit(timeout_sec, limits)
            if limit <= 0:
                raise DirectCommitGeneratorError(
                    message=f"書き込み後の生成 {generator_id} を動かす時間が残っていません",
                    script=generator_id,
                    reason="時間が残っていない",
                    next_steps=["生成の所要時間を確認してから再実行してください"],
                )
            try:
                entry = target.source.script("generators", generator_id)
            except KeyError as error:
                raise DirectCommitGeneratorError(
                    message=f"書き込み後の生成 {generator_id} が配信元にありません",
                    script=generator_id,
                    reason="生成が配信元に無い",
                    next_steps=["配信元の設定の generators[] を確認してください"],
                ) from error
            script = " ".join(entry.run)
            try:
                run_script(
                    entry.run,
                    cwd=target.config_base,
                    args=[str(path) for path in paths],
                    timeout_sec=limit,
                    limit_key=key,
                )
            except ScriptError as error:
                raise DirectCommitGeneratorError(
                    message=f"書き込み後の生成 {generator_id}（{script}）が失敗しました: {error}",
                    script=script,
                    reason=str(error),
                    next_steps=["生成のスクリプトを確認してから再実行してください"],
                ) from error
