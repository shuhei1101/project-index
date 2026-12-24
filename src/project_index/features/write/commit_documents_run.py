"""書き込みの API の 1 回の直コミットの手順。"""

from __future__ import annotations

import dataclasses
import functools
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from project_index.features.access import service as access_service
from project_index.features.access.types import Target
from project_index.features.access.workplace import base_of
from project_index.features.changes.compare import diff_lines
from project_index.features.documents.store import DocumentStore
from project_index.features.sources.config_rows import columns_schema
from project_index.features.sources.types import (
    ServedSource,
    SourceConfig,
)
from project_index.features.validation.service import DocumentChecker
from project_index.features.write.commit_plan import (
    CommitPlan,
    DirtyFiles,
    check_clean,
)
from project_index.features.write.commit_types import (
    CommitDocumentsRequest,
    CommitDocumentsResult,
    ConflictResult,
    ScriptRunResult,
)
from project_index.features.write.conflict import (
    CONFLICT_ERRORS,
    keep_in_branch,
    verify_base_commit,
)
from project_index.features.write.secrets import secret_findings
from project_index.features.write.source_config import (
    SOURCE_CONFIG_FILE,
    check_source_config_content,
)
from project_index.features.write.types import (
    CommitResult,
    SourceConfigResult,
)
from project_index.shared.deadline import CallLimits
from project_index.shared.errors import (
    ProjectIndexError,
    ValidationFailedError,
    VersionMismatchError,
    Violation,
    WriteDeadlineExceededError,
)
from project_index.shared.hashing import content_hash
from project_index.shared.narrowing import is_dict
from project_index.shared.yaml_io import (
    load_yaml,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.write.types import SourceConfigWrite
    from project_index.shared.json_types import YamlMapping, YamlObject

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.write.commit_checks import pending_paths, run_commit_generators
from project_index.features.write.commit_documents_apply import (
    CommittedDocuments,
    apply_commit_documents,
    check_commit_documents_content,
)
from project_index.features.write.commit_target import commit_write_target
from project_index.features.write.delete_apply import remove_documents
from project_index.features.write.dispatch import check_before_write
from project_index.features.write.session import WriteSession

logger = logging.getLogger(__name__)


def protected_only(error: ProjectIndexError) -> bool:
    """検査の不合格の違反が全て書き換えられないキーのときに真を返す。"""
    if not isinstance(error, ValidationFailedError) or not error.violations:
        return False
    return all(item.rule == "protected_key" for item in error.violations)


@dataclass
class CommitDocumentsRun:
    """書き込みの API の 1 回の要求の、今のブランチと一時のワークツリーへの書き込み。"""

    request: CommitDocumentsRequest
    source: ServedSource
    plan: CommitPlan
    committable: frozenset[str]
    store: DocumentStore
    checker: DocumentChecker
    timeout_sec: float
    state_dir: Path
    now: datetime
    limits: CallLimits
    # `base_commit` を解いた 40 桁の SHA（取得と取り込みの後に確かめる）
    base_sha: str = ""
    # 最後に当てた書き込みと削除の結果
    done: list[CommittedDocuments] = field(default_factory=list[CommittedDocuments])
    # 取り込んだ後のワークツリーの project-index.yaml（書き換えられないキーを比べる相手と差分の前）
    config_current: str | None = None

    def prepare(self, target: Target) -> tuple[WriteSession, CommittedDocuments]:
        """書く場所の内容と設定で、書き込みと削除を当てて直コミットの確認まで進める。"""
        # 配信元の設定を書き換えるときは、書き換えた後の設定のスキーマで続く書き込みと削除を確かめる
        if self.request.source_config is not None:
            target = self.prepare_source_config(target)
        session = WriteSession(self.store, target, deadline=self.limits.write_deadline)
        committed, changed, before = apply_commit_documents(
            session, self.checker, self.request, self.now
        )
        # 許可は今の配信元の設定で判定する（一時のワークツリーの設定は使用しない）
        removed = (
            frozenset(document.id for document in committed.deleted.accepted)
            if committed.deleted is not None
            else frozenset[str]()
        )
        check_commit_documents_content(
            self.source, self.committable, changed, before, session.docs, removed
        )
        if committed.deleted is not None:
            remove_documents(session, committed.deleted.accepted)
        # 配信元の設定の書き換えも、同じコミットで書くファイルにする
        if self.request.source_config is not None:
            session.pending[SOURCE_CONFIG_FILE] = self.request.source_config.content
        self.done[:] = [committed]
        return session, committed

    def prepare_source_config(self, target: Target) -> Target:
        """書く場所の project-index.yaml とバージョンを照合して検査し、書き換えた後の設定の書く場所を返す。"""
        request = cast("SourceConfigWrite", self.request.source_config)
        current = (target.base / SOURCE_CONFIG_FILE).read_text(encoding="utf-8")
        # 最初に当てる書く場所（取り込んだ後の今のブランチのワークツリー）の内容を、比べる相手にする
        if self.config_current is None:
            self.config_current = current
        if content_hash(current) != request.expected_version:
            raise VersionMismatchError(
                message=(
                    f"{self.source.id} の配信元の設定は参照した後に変わっています"
                    f"（今のバージョン {content_hash(current)}）"
                ),
                current=content_hash(current),
                diff=diff_lines(current, request.content),
                violations=[
                    Violation(
                        path="sourceConfig",
                        rule="配信元の設定のバージョンが今のバージョンと違います",
                        fix="配信元の設定の原本を再取得してから、新しいバージョンで再実行してください",
                    )
                ],
                next_steps=["GET /sources/{source}/config/file で再取得してから再実行してください"],
            )
        # 書き換えられないキーは今のブランチの内容と比べ、スキーマと起動の検証は書く場所で行う
        value = check_source_config_content(
            request.content, current=self.config_current, root=target.base
        )
        _check_source_config_secrets(self.config_current, value)
        config = SourceConfig.model_validate(value)
        # SQLite の表の行のスキーマは、書き換えた後の列の説明から作り直して設定と一致させる
        sqlite_schemas = {
            row.id: columns_schema(row) for row in config.documents if row.sqlite is not None
        }
        source = dataclasses.replace(
            target.source, config=config, schemas={**target.source.schemas, **sqlite_schemas}
        )
        return dataclasses.replace(target, source=source)

    def reload_after_push(self, reload_sources: Callable[[], object]) -> bool | None:
        """配信元の設定をプッシュしたときだけ配信元を再読み込みし、成否を返す（失敗してもコミットは戻さない）。"""
        if self.request.source_config is None:
            return None
        try:
            reload_sources()
        except Exception as error:  # noqa: BLE001 - 再読み込みの失敗は応答の reloaded で伝える
            logger.warning("配信元の設定の再読み込みに失敗した（%s・%s）", self.source.id, error)
            return False
        return True

    def verify_base(self) -> None:
        """編集を始めたときのコミットがクローンにあり、コミットするブランチの祖先かを確かめる。"""
        if self.request.base_commit is not None and not self.base_sha:
            self.base_sha = verify_base_commit(
                self.request.base_commit,
                plan=self.plan,
                timeout=self.limits.write_deadline.remaining(),
            )

    def write_pending(self, session: WriteSession, committed: CommittedDocuments) -> list[Path]:
        """書き込みと削除を書き、生成を動かして、書いたファイルを返す。"""
        check_before_write(self.limits)
        touched = session.write_pending()
        run_commit_generators(
            session.target, committed.tables, touched, self.timeout_sec, self.limits
        )
        return touched

    def write_once(self, dirty: DirtyFiles) -> list[Path]:
        """今のブランチのワークツリーで当てて書く（直コミットを進めるが 1 つのコミットにする）。"""
        self.verify_base()
        session, committed = self.prepare(commit_write_target(self.source, self.plan))
        check_clean(dirty, pending_paths(session, self.plan))
        return self.write_pending(session, committed)

    def write_in_branch(self, folder: Path, *, write: bool) -> list[Path]:
        """一時のワークツリーを書く場所にして、同じ当て・確認・書き込み・生成を行う。"""
        session, committed = self.prepare(_conflict_write_target(self.source, self.plan, folder))
        if not write:
            return []
        return self.write_pending(session, committed)

    def keep(self, error: ProjectIndexError, *, write: bool) -> tuple[str, str] | None:
        """衝突した要求を、編集を始めたときのコミットの一時のワークツリーでブランチに残す。"""
        try:
            return keep_in_branch(
                self.plan,
                base_sha=self.base_sha,
                write_once=functools.partial(self.write_in_branch, write=write),
                state_dir=self.state_dir,
                commit=write,
                now=self.now,
                timeout=self.limits.write_deadline.remaining(),
                respond_by=self.limits.respond_by,
            )
        except WriteDeadlineExceededError:
            raise
        except Exception as kept_error:
            # 今の書き換えられないキーと違う: 衝突にせず、一時のワークツリーで断った理由で断る
            if isinstance(kept_error, ProjectIndexError) and protected_only(kept_error):
                raise
            # 検査の不合格でない失敗（git の失敗など）: 原因を追えるようにログに出す
            if not isinstance(kept_error, CONFLICT_ERRORS):
                logger.warning(
                    "衝突したときのブランチに残せなかった（%s・%s・%s）",
                    self.source.id,
                    self.request.base_commit,
                    kept_error,
                )
            # 一時のワークツリーでも合格しない: 今のブランチで断った理由で断る
            raise error from kept_error

    def dry_run(self) -> CommitDocumentsResult:
        """試しに書く: 確認だけを行い、衝突したら一時のワークツリーでも確認する。"""
        self.verify_base()
        try:
            self.prepare(commit_write_target(self.source, self.plan))
        except CONFLICT_ERRORS as error:
            if self.request.base_commit is None:
                raise
            self.keep(error, write=False)
            conflict = _conflict_of(None, self.base_sha, error, None)
            return self.result_of(applied=False, commit=None, conflict=conflict)
        return self.result_of(applied=False, commit=None)

    def finish_conflict(
        self,
        kept: tuple[str, str] | None,
        error: ProjectIndexError,
        script: ScriptRunResult | None,
    ) -> CommitDocumentsResult:
        """衝突したときのスクリプトの結果を添えて、衝突したときの結果を返す。"""
        conflict = _conflict_of(kept, self.base_sha, error, script)
        return self.result_of(applied=False, commit=None, conflict=conflict)

    def conflict_env(self, kept: tuple[str, str] | None) -> dict[str, str]:
        """衝突したときのスクリプトに指定する環境変数を作る。"""
        branch, sha = kept or ("", "")
        return {
            "PROJECT_INDEX_SOURCE": self.source.id,
            "PROJECT_INDEX_CONFLICT_BRANCH": branch,
            "PROJECT_INDEX_CONFLICT_COMMIT": sha,
            "PROJECT_INDEX_BASE_COMMIT": self.base_sha,
            "PROJECT_INDEX_TARGET_BRANCH": self.plan.branch,
            "PROJECT_INDEX_COMMIT_MESSAGE": self.plan.message,
        }

    def result_of(
        self,
        *,
        applied: bool,
        commit: CommitResult | None,
        conflict: ConflictResult | None = None,
        reloaded: bool | None = None,
    ) -> CommitDocumentsResult:
        """最後に当てた書き込みと削除の結果を返す。"""
        committed = self.done[0]
        deleted = committed.deleted
        source_config = None
        # 配信元の設定を受けたときだけ、書き込んだ後のバージョン・差分・再読み込みを持つ
        if self.request.source_config is not None:
            content = self.request.source_config.content
            source_config = SourceConfigResult(
                version=content_hash(content),
                diff=diff_lines(self.config_current or "", content),
                reloaded=bool(reloaded),
            )
        return CommitDocumentsResult(
            applied=applied,
            writes=committed.applied.results,
            deletes=[] if deleted is None else deleted.results,
            unlinked=[] if deleted is None else deleted.unlinked,
            commit=commit,
            conflict=conflict,
            source_config=source_config,
        )


def _check_source_config_secrets(current: str, value: YamlMapping) -> None:
    """書き換えた後の配信元の設定の変わった値から、秘密の値の書式に該当する箇所を断る。"""
    before = load_yaml(current)
    findings = secret_findings(cast("YamlObject", before) if is_dict(before) else None, value)
    if findings:
        raise ValidationFailedError(
            message=f"配信元の設定が検査に合格しません（{len(findings)} 件）",
            violations=[
                Violation(
                    path=f"sourceConfig.{finding.path}",
                    rule=f"秘密の値（{finding.kind}）を含む",
                    fix="値を取り除いてから再実行してください",
                )
                for finding in findings
            ],
        )


def _conflict_write_target(source: ServedSource, plan: CommitPlan, folder: Path) -> Target:
    """一時のワークツリーの設定で書く場所を作る（scope.write は確かめない）。"""
    relative = plan.base.relative_to(plan.worktree)
    root = folder if relative == Path() else Path(*folder.parts[: -len(relative.parts)])
    reloaded = access_service.load_source_at(
        source, root, exclusion_check=search_exclude_violations
    )
    return Target(reloaded, base_of(reloaded, root), None, root, "commit")


def main_clone(plan: CommitPlan) -> Path:
    """計画のリポジトリのクローン本体の直下を返す。"""
    return plan.repo.parent if plan.repo.name == ".git" else plan.repo


def _conflict_violations(error: ProjectIndexError) -> list[Violation]:
    """今のブランチで送出されたエラーを、problem+json の `errors[]` と同じ違反にする。"""
    violations: list[Violation] | None = getattr(error, "violations", None)
    if violations:
        return list(violations)
    doc_id = getattr(error, "doc_id", "") or ""
    return [
        Violation(
            path=doc_id,
            rule=error.message,
            fix=error.next_steps[0] if error.next_steps else "",
        )
    ]


def _conflict_of(
    kept: tuple[str, str] | None,
    base_sha: str,
    error: ProjectIndexError,
    script: ScriptRunResult | None,
) -> ConflictResult:
    """衝突したときの結果を作る（試しに書くときはブランチとコミットを持たない）。"""
    return ConflictResult(
        branch=None if kept is None else kept[0],
        commit=None if kept is None else kept[1],
        base_commit=base_sha,
        errors=_conflict_violations(error),
        script=script,
    )
