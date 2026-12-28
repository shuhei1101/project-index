from __future__ import annotations

import dataclasses
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.access import service as access_service
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.seen.store import SeenStore
from project_index.features.settings.types import OnConflictScript
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.validation.service import DocumentChecker
from project_index.features.write import commit_documents as commit_documents_module
from project_index.features.write.commit_documents import (
    commit_documents,
    commit_documents_locked,
    finish_commit_documents,
)
from project_index.features.write.commit_types import (
    CommitDocumentsRequest,
    CommitDocumentsResult,
)
from project_index.features.write.locks import RepositoryLocks, SourceLocks
from project_index.features.write.operations import (
    CreateOp,
    Operation,
    ReplaceTextOp,
    UpdateOp,
)
from project_index.features.write.service import delete_docs, write_docs
from project_index.features.write.types import (
    CommitSpec,
    DeleteRequest,
    DeleteResult,
    DeleteTarget,
    SourceConfigWrite,
    WriteRequest,
    WriteResult,
)
from project_index.shared.commit_errors import (
    BaseCommitUnusableError,
    DirectCommitNotPermittedError,
    SourceConfigNotPermittedError,
)
from project_index.shared.deadline import Deadline
from project_index.shared.errors import (
    ValidationFailedError,
    VersionMismatchError,
)
from project_index.shared.hashing import content_hash, value_hash
from tests.conftest import load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from project_index.features.write.commit_documents import CommitDocumentsPending
    from project_index.shared.deadline import CallLimits


DOC_1 = "id: doc-1\nname: 文書 1\n"


DOC_2 = "id: doc-2\nname: 文書 2\n"


SCHEMA = "title: rule\ntype: object\nrequired: [id, name]\n"


@dataclass
class WriteEnv:
    """書き込みに渡す部品と、作業場所・書き込み先のフォルダ。"""

    registry: SourceRegistry
    store: DocumentStore
    checker: DocumentChecker
    seen: SeenStore
    locks: SourceLocks
    source: ServedSource
    clone: Path
    worktree: Path
    repo_locks: RepositoryLocks = field(default_factory=RepositoryLocks)
    # 書き込みの作業場所。`paths_base` の配信元は、ワークツリーの中の配信元のフォルダ
    workplace: Path | None = None

    def write(
        self, now: datetime | None = None, limits: CallLimits | None = None, **request: object
    ) -> WriteResult:
        return write_docs(
            WriteRequest.model_validate({"cwd": str(self.workplace or self.worktree), **request}),
            registry=self.registry,
            store=self.store,
            checker=self.checker,
            seen=self.seen,
            locks=self.locks,
            repo_locks=self.repo_locks,
            timeout_sec=10,
            now=now,
            limits=limits,
        )

    def delete(self, limits: CallLimits | None = None, **request: object) -> DeleteResult:
        return delete_docs(
            DeleteRequest.model_validate({"cwd": str(self.worktree), **request}),
            registry=self.registry,
            store=self.store,
            checker=self.checker,
            locks=self.locks,
            repo_locks=self.repo_locks,
            timeout_sec=10,
            limits=limits,
        )


@pytest.fixture
def make_env(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., WriteEnv]:
    """git リポジトリとそのワークツリー x を持つ配信元と、書き込みの部品を作る関数を返す。"""

    def keep_source(source: ServedSource, _root: Path, *, exclusion_check: object) -> ServedSource:
        # 配信元はメモリ上の設定で作るため、ワークツリーの設定の再読み込みは受け取った配信元のまま返す
        return source

    monkeypatch.setattr(access_service, "load_source_at", keep_source)

    def _make(
        files: dict[str, str] | None = None,
        *,
        tables: list[DocumentTable] | None = None,
        generators: list[ScriptEntry] | None = None,
        config_dir: str | None = None,
        **config_overrides: object,
    ) -> WriteEnv:
        clone = git_repo(
            files
            or {
                "docs/rule/doc-1.yaml": DOC_1,
                "docs/rule/doc-2.yaml": DOC_2,
                "schemas/rule.schema.yaml": SCHEMA,
            }
        )
        worktree = clone / ".claude" / "worktrees" / "x"
        run_git(clone, "worktree", "add", "-b", "feat/x", str(worktree))
        rows = tables or [
            DocumentTable(
                id="rules",
                paths=["docs/rule/*.yaml"],
                schema_path="schemas/rule.schema.yaml",
            )
        ]
        config = make_source_config(documents=rows, generators=generators or [], **config_overrides)
        # `paths_base` の配信元: 設定のファイルと書き込める作業場所を `root` の下の `config_dir` にする
        source_folder = clone if config_dir is None else clone / config_dir
        source = make_served_source(
            id="sample",
            root=clone,
            config=config,
            is_git=True,
            repo_root=clone,
            scope_write=[str(source_folder)],
            worktree_globs=[str(clone / ".claude" / "worktrees" / "*")],
            schemas={"rules": {"type": "object", "required": ["id", "name"]}},
            config_dir=PurePosixPath(config_dir or "."),
            config_files=[source_folder / "project-index.yaml"],
        )
        store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
        return WriteEnv(
            registry=make_registry(source),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            seen=SeenStore(tmp_path / "seen.sqlite3", retention_days=7),
            locks=SourceLocks(),
            source=source,
            clone=clone,
            worktree=worktree,
            workplace=None if config_dir is None else worktree / config_dir,
        )

    return _make


@dataclass
class CommitEnv:
    """直コミットの配信元と、ベアリポジトリ・data のワークツリー・呼べる作業場所。"""

    env: WriteEnv
    bare: Path
    develop: Path
    local: Path


@pytest.fixture
def make_commit_env(
    tmp_path: Path,
    run_git: Callable[..., str],
    make_env: Callable[..., WriteEnv],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    make_registry: Callable[..., SourceRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., CommitEnv]:
    """data へ直コミットする配信元と、ベアリポジトリへプッシュできるクローンを作る関数を返す。"""
    for name, value in {
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }.items():
        monkeypatch.setenv(name, value)

    def _make(
        generators: list[ScriptEntry] | None = None,
        write_api_kinds: list[str] | None = None,
        on_conflict: OnConflictScript | None = None,
        files_kind: bool = False,
    ) -> CommitEnv:
        # files_kind は、本文の直コミットを断る種類 files の行と本文のファイルを加える
        files = {
            "docs/rule/doc-1.yaml": DOC_1,
            "docs/note/note-1.yaml": "id: note-1\nname: メモ\n",
            "docs/term/term-1.yaml": "id: term-1\nname: 用語\n",
            "schemas/rule.schema.yaml": SCHEMA,
        }
        if files_kind:
            files |= {"docs/files/index.yaml": FILES_INDEX, "docs/files/f1.md": F1_BODY}
        env = make_env(files)
        bare = tmp_path / "remote.git"
        run_git(tmp_path, "init", "--bare", "-b", "data", str(bare))
        run_git(env.clone, "remote", "add", "origin", str(bare))
        run_git(env.clone, "push", "origin", "HEAD:data")
        run_git(env.clone, "fetch", "origin")
        develop = env.clone / ".claude" / "worktrees" / "data"
        run_git(env.clone, "worktree", "add", "--track", "-b", "data", str(develop), "origin/data")
        local = tmp_path / "local"
        local.mkdir()
        after_write = ["index"] if generators else []
        tables = [
            DocumentTable(
                id="rules",
                paths=["docs/rule/*.yaml"],
                schema_path="schemas/rule.schema.yaml",
                after_write=after_write,
            ),
            DocumentTable(
                id="notes", paths=["docs/note/*.yaml"], schema_path="schemas/rule.schema.yaml"
            ),
            DocumentTable(
                id="terms", paths=["docs/term/*.yaml"], schema_path="schemas/rule.schema.yaml"
            ),
        ]
        direct_commit = DirectCommitConfig(branch="data", kinds=["rules", "terms"])
        if files_kind:
            tables.append(_files_table())
            direct_commit = DirectCommitConfig(
                branch="data", kinds=["rules", "terms", "files"], metadata_only_kinds=["files"]
            )
        config = make_source_config(
            documents=tables, generators=generators or [], direct_commit=direct_commit
        )
        rule_schema = {"type": "object", "required": ["id", "name"]}
        source = make_served_source(
            id="sample",
            root=env.clone,
            config=config,
            is_git=True,
            repo_root=env.clone,
            scope_write=[str(env.clone)],
            worktree_globs=[str(env.clone / ".claude" / "worktrees" / "*")],
            schemas={
                "rules": rule_schema,
                "notes": rule_schema,
                "terms": rule_schema,
                "files": rule_schema,
            },
            storage="git",
            direct_commit_scope=[str(local)],
            direct_commit_kinds={"terms": ["/other"]},
            direct_commit_write_api_kinds=write_api_kinds or [],
            **({} if on_conflict is None else {"direct_commit_on_conflict": on_conflict}),
        )
        env.source = source
        env.registry = make_registry(source)
        env.worktree = local
        return CommitEnv(env=env, bare=bare, develop=develop, local=local)

    return _make


FILES_INDEX = "items:\n  - id: f1\n    name: 案内\n    path: f1.md\n"


F1_BODY = "[文書 1](id:doc-1)\n"


F1_VERSION = value_hash([{"id": "f1", "name": "案内", "path": "f1.md"}, F1_BODY])


def _files_table() -> DocumentTable:
    """本文の直コミットを断る種類 files の `records`・`body_file` の行を返す。"""
    return DocumentTable(
        id="files",
        paths=["docs/files/index.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="path",
    )


def _no_reload() -> None:
    """配信元の再読み込みの偽物（何もしない）。"""


def _commit_documents(
    commit_env: CommitEnv,
    reload_sources: Callable[[], object] = _no_reload,
    **request: object,
) -> CommitDocumentsResult:
    """書き込みと削除の直コミットを、コミットの説明を付けて呼ぶ。"""
    env = commit_env.env
    return commit_documents(
        cast("Callable[..., CommitDocumentsRequest]", CommitDocumentsRequest)(
            source="sample", commit=CommitSpec(message="docs: 更新する"), **request
        ),
        registry=env.registry,
        store=env.store,
        checker=env.checker,
        locks=env.locks,
        repo_locks=env.repo_locks,
        timeout_sec=10,
        state_dir=commit_env.local.parent / "state",
        reload_sources=reload_sources,
    )


def test_commit_documents(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """書き込みと削除を 1 つのコミットにする（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    writes = [CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})]
    deletes = [DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1))]
    # 実行
    result = _commit_documents(commit_env, writes=writes, deletes=deletes)
    # 検証
    assert result.applied is True
    assert [item.status for item in result.writes] == ["created"]
    assert [item.status for item in result.deletes] == ["deleted"]
    assert result.commit is not None
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == result.commit.sha
    assert run_git(commit_env.bare, "rev-parse", "data~1").strip() == remote_head
    changed = run_git(commit_env.bare, "diff", "--name-only", "data~1", "data").split()
    assert changed == ["docs/rule/doc-1.yaml", "docs/rule/doc-9.yaml"]


def test_commit_documents_when_not_permitted(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """書き込みの API の許可が無ければ取得の前に断る（異常系）。"""
    # 準備
    commit_env = make_commit_env()
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    writes = [CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})]
    # 実行・検証
    with pytest.raises(DirectCommitNotPermittedError, match="write_api_kinds"):
        _commit_documents(commit_env, writes=writes)
    assert not (commit_env.develop / "docs/rule/doc-9.yaml").exists()
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_disallowed_kind_rewritten(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """配信元が許可していない種類の参照元が書き換わると検査の不合格（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    note = commit_env.develop / "docs/note/note-1.yaml"
    note.write_text("id: note-1\nname: メモ\nrelated:\n  - to: doc-1\n", encoding="utf-8")
    run_git(commit_env.develop, "commit", "-am", "note-1 から doc-1 を参照する")
    run_git(commit_env.develop, "push", "origin", "data")
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    deletes = [DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1))]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, deletes=deletes, on_referenced="unlink")
    assert info.value.violations[0].path.startswith("deletes[0]")
    assert (commit_env.develop / "docs/rule/doc-1.yaml").exists()
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_body_not_allowed(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """本文の直コミットを断る種類の本文の変更を含む要求を断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules", "files"], files_kind=True)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    writes = [
        UpdateOp(
            op="update",
            id="doc-1",
            expected_version=content_hash(DOC_1),
            set={"name": "変えた文書 1"},
        ),
        UpdateOp(op="update", id="f1", expected_version=F1_VERSION, set={"@body": "x\n"}),
    ]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, writes=writes)
    assert [item.path.startswith("writes[1]") for item in info.value.violations] == [True]
    assert (commit_env.develop / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert (commit_env.develop / "docs/files/f1.md").read_text(encoding="utf-8") == F1_BODY
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_one_invalid(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """1 つの操作の違反でどれも書かない（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    writes = [
        CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"}),
        CreateOp(op="create", kind="rules", data={"id": "doc-8"}),
    ]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, writes=writes)
    assert info.value.violations[0].path.startswith("writes[1]")
    assert not (commit_env.develop / "docs/rule/doc-9.yaml").exists()
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_dry_run(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """試しに書くと何も変えない（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    writes = [CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})]
    deletes = [DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1))]
    # 実行
    result = _commit_documents(commit_env, writes=writes, deletes=deletes, dry_run=True)
    # 検証
    assert result.applied is False
    assert result.commit is None
    assert not (commit_env.develop / "docs/rule/doc-9.yaml").exists()
    assert (commit_env.develop / "docs/rule/doc-1.yaml").exists()
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_sqlite_kind(
    make_commit_env: Callable[..., CommitEnv],
    make_notes_db: Callable[..., Path],
    make_registry: Callable[..., SourceRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """直コミットを許可していても SQLite の行の文書を断る（異常系）。"""
    from project_index.features.write import direct_commit as direct_commit_module
    from project_index.shared.errors import ReadOnlyKindError
    from tests.unit.project_index.conftest import notes_db_table

    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    env = commit_env.env
    make_notes_db(env.clone)
    config = env.source.config.model_copy(
        update={
            "documents": [*env.source.config.documents, notes_db_table()],
            "direct_commit": DirectCommitConfig(
                branch="data", kinds=["rules", "terms", "notes_db"]
            ),
        }
    )
    source = dataclasses.replace(
        env.source, config=config, direct_commit_write_api_kinds=["rules", "notes_db"]
    )
    env.source = source
    env.registry = make_registry(source)
    git_calls: list[list[str]] = []

    def recording(args: list[str], *_rest: object, **_kwargs: object) -> str | bytes:
        git_calls.append(list(args))
        msg = "git を呼んだ"
        raise AssertionError(msg)

    monkeypatch.setattr(direct_commit_module, "run_git", recording)
    writes = [UpdateOp(op="update", id="n1", expected_version="000000", set={"title": "書き換え"})]
    # 実行・検証
    with pytest.raises(ReadOnlyKindError):
        _commit_documents(commit_env, writes=writes)
    assert git_calls == []


DOC_1_CHANGED = "id: doc-1\nname: ほかの変更\n"


def _conflicting(commit_env: CommitEnv, run_git: Callable[..., str]) -> str:
    """今のコミットを返した後に、ほかの変更で doc-1 を書き換えてプッシュする。"""
    base = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    (commit_env.develop / "docs/rule/doc-1.yaml").write_text(DOC_1_CHANGED, encoding="utf-8")
    run_git(commit_env.develop, "commit", "-am", "ほかの変更で doc-1 を書き換える")
    run_git(commit_env.develop, "push", "origin", "data")
    return base


def _update_doc_1() -> list[Operation]:
    """編集を始めたときの doc-1 のバージョンで doc-1 を書き換える操作。"""
    return [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "修正"}
        )
    ]


def _conflict_branches(commit_env: CommitEnv, run_git: Callable[..., str]) -> list[str]:
    """クローンにある衝突したときのブランチの名前。"""
    listed = run_git(
        commit_env.env.clone, "branch", "--list", "--format=%(refname:short)", "project-index/*"
    )
    return listed.split()


ECHO_BRANCH = OnConflictScript(
    command=[
        sys.executable,
        "-c",
        "import os; print(os.environ['PROJECT_INDEX_CONFLICT_BRANCH'], end='')",
    ]
)


def test_commit_documents_when_conflict(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """衝突したら修正をブランチに残してスクリプトを実行する（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"], on_conflict=ECHO_BRANCH)
    base = _conflicting(commit_env, run_git)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    # 実行
    result = _commit_documents(commit_env, writes=_update_doc_1(), base_commit=base[:7])
    # 検証
    assert result.applied is False
    assert result.commit is None
    assert result.conflict is not None
    assert result.conflict.base_commit == base
    assert result.conflict.branch is not None
    assert result.conflict.commit is not None
    assert result.conflict.errors != []
    clone = commit_env.env.clone
    assert run_git(clone, "rev-parse", f"{result.conflict.branch}~1").strip() == base
    assert run_git(clone, "rev-parse", result.conflict.branch).strip() == result.conflict.commit
    assert run_git(clone, "show", f"{result.conflict.branch}:docs/rule/doc-1.yaml") == (
        "id: doc-1\nname: 修正\n"
    )
    assert result.conflict.script is not None
    assert result.conflict.script.exit_code == 0
    assert result.conflict.script.stdout == result.conflict.branch
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head
    assert run_git(commit_env.develop, "rev-parse", "HEAD").strip() == remote_head
    assert (commit_env.develop / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == (
        DOC_1_CHANGED
    )


def test_commit_documents_when_conflict_without_script(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """スクリプトの指定が無ければブランチだけを残す（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    base = _conflicting(commit_env, run_git)
    # 実行
    result = _commit_documents(commit_env, writes=_update_doc_1(), base_commit=base)
    # 検証
    assert result.conflict is not None
    assert result.conflict.branch is not None
    assert _conflict_branches(commit_env, run_git) == [result.conflict.branch]
    assert result.conflict.script is None


def test_commit_documents_when_conflict_deleted(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """書き換える文書が削除されていてもブランチに残す（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    base = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    run_git(commit_env.develop, "rm", "-q", "docs/rule/doc-1.yaml")
    run_git(commit_env.develop, "commit", "-m", "ほかの変更で doc-1 を削除する")
    run_git(commit_env.develop, "push", "origin", "data")
    # 実行
    result = _commit_documents(commit_env, writes=_update_doc_1(), base_commit=base)
    # 検証
    assert result.conflict is not None
    assert result.conflict.branch is not None
    assert [item.rule for item in result.conflict.errors] != []
    clone = commit_env.env.clone
    assert run_git(clone, "show", f"{result.conflict.branch}:docs/rule/doc-1.yaml") == (
        "id: doc-1\nname: 修正\n"
    )


def test_commit_documents_when_conflict_invalid_at_base(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """編集を始めたときのコミットでも合格しなければ今のブランチの理由で断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    base = _conflicting(commit_env, run_git)
    writes = [
        UpdateOp(op="update", id="doc-1", expected_version=content_hash(DOC_1), unset=["name"])
    ]
    worktrees = run_git(commit_env.env.clone, "worktree", "list")
    # 実行・検証
    with pytest.raises(VersionMismatchError):
        _commit_documents(commit_env, writes=writes, base_commit=base)
    assert _conflict_branches(commit_env, run_git) == []
    assert run_git(commit_env.env.clone, "worktree", "list") == worktrees


def test_commit_documents_when_base_unusable(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """起点に使えない編集を始めたときのコミットを断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    missing = "0123456789abcdef0123456789abcdef01234567"
    # 実行・検証
    with pytest.raises(BaseCommitUnusableError) as info:
        _commit_documents(commit_env, writes=_update_doc_1(), base_commit=missing)
    assert info.value.reason == "not_found"
    assert run_git(commit_env.develop, "status", "--porcelain").strip() == ""
    assert run_git(commit_env.develop, "rev-parse", "HEAD").strip() == remote_head


def test_commit_documents_when_conflict_dry_run(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """試しに書くと衝突してもブランチを作らない（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"], on_conflict=ECHO_BRANCH)
    base = _conflicting(commit_env, run_git)
    # 実行
    result = _commit_documents(commit_env, writes=_update_doc_1(), base_commit=base, dry_run=True)
    # 検証
    assert result.applied is False
    assert result.conflict is not None
    assert result.conflict.base_commit == base
    assert result.conflict.branch is None
    assert result.conflict.commit is None
    assert result.conflict.script is None
    assert _conflict_branches(commit_env, run_git) == []


def test_commit_documents_when_not_conflict_error(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """衝突にしないエラーは今と同じに断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    base = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    writes = [CreateOp(op="create", kind="terms", data={"id": "term-2", "name": "用語 2"})]
    # 実行・検証
    with pytest.raises(DirectCommitNotPermittedError):
        _commit_documents(commit_env, writes=writes, base_commit=base)
    assert _conflict_branches(commit_env, run_git) == []


def test_commit_documents_when_conflict_kind_removed(
    make_commit_env: Callable[..., CommitEnv],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """編集を始めた後に直コミットの許可から外した種類はブランチに残さない（異常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules", "terms"])
    base = _conflicting(commit_env, run_git)
    # 今の配信元の設定では rules を許可から外し、編集を始めたときの設定では許可していたことにする
    started = commit_env.env.source
    removed = dataclasses.replace(
        started,
        config=started.config.model_copy(
            update={"direct_commit": DirectCommitConfig(branch="data", kinds=["terms"])}
        ),
    )

    def get_for_docs(_source_id: str) -> ServedSource:
        return removed

    monkeypatch.setattr(commit_env.env.registry, "get_for_docs", get_for_docs)

    def load_at(source: ServedSource, root: Path, *, exclusion_check: object) -> ServedSource:
        # 一時のワークツリーでは、編集を始めたときの設定を読んだことにする
        return source if root == commit_env.develop else started

    monkeypatch.setattr(access_service, "load_source_at", load_at)
    # 実行・検証
    with pytest.raises(VersionMismatchError):
        _commit_documents(commit_env, writes=_update_doc_1(), base_commit=base)
    assert _conflict_branches(commit_env, run_git) == []


SOURCE_CONFIG_TEXT = (
    "# 配信元の設定\n"
    "name: sample\n"
    "description: 前の説明\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "generators:\n"
    "  - id: index\n"
    "    run: [python3, scripts/index.py]\n"
)


def _source_config_env(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
    *,
    write_api_config: bool = True,
    content: str = SOURCE_CONFIG_TEXT,
) -> CommitEnv:
    """project-index.yaml をコミットし、配信元の設定の直コミットを許可した配信元にする。"""
    commit_env = make_commit_env(write_api_kinds=["rules"])
    (commit_env.develop / "project-index.yaml").write_text(content, encoding="utf-8")
    run_git(commit_env.develop, "add", "project-index.yaml")
    run_git(commit_env.develop, "commit", "-m", "配信元の設定を追加する")
    run_git(commit_env.develop, "push", "origin", "data")
    started = commit_env.env.source
    source = dataclasses.replace(
        started,
        config=started.config.model_copy(
            update={
                "direct_commit": DirectCommitConfig(
                    branch="data", kinds=["rules", "terms"], config=True
                )
            }
        ),
        config_files=[started.root / "project-index.yaml"],
        direct_commit_write_api_config=write_api_config,
    )
    commit_env.env.source = source
    commit_env.env.registry = make_registry(source)
    return commit_env


def _source_config(content: str, expected_version: str | None = None) -> SourceConfigWrite:
    """配信元の設定の書き換えを作る。"""
    version = content_hash(SOURCE_CONFIG_TEXT) if expected_version is None else expected_version
    return SourceConfigWrite(content=content, expected_version=version)


def test_commit_documents_when_source_config(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """配信元の設定と文書を 1 つのコミットにして再読み込みする（正常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    reloaded: list[bool] = []
    content = SOURCE_CONFIG_TEXT.replace("前の説明", "後の説明")
    writes = [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "修正"}
        )
    ]
    # 実行
    result = _commit_documents(
        commit_env,
        reload_sources=lambda: reloaded.append(True),
        writes=writes,
        source_config=_source_config(content),
    )
    # 検証
    assert result.applied is True
    assert result.source_config is not None
    assert result.source_config.reloaded is True
    assert result.source_config.version == content_hash(content)
    assert reloaded == [True]
    assert run_git(commit_env.bare, "rev-parse", "data~1").strip() == remote_head
    changed = run_git(commit_env.bare, "diff", "--name-only", "data~1", "data").split()
    assert changed == ["docs/rule/doc-1.yaml", "project-index.yaml"]
    assert run_git(commit_env.bare, "show", "data:project-index.yaml") == content


def test_commit_documents_when_source_config_not_permitted(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """配信元の設定の許可が無ければ取得の前に断る（異常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git, write_api_config=False)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    content = SOURCE_CONFIG_TEXT.replace("前の説明", "後の説明")
    # 実行・検証
    with pytest.raises(SourceConfigNotPermittedError, match="sample"):
        _commit_documents(commit_env, source_config=_source_config(content))
    assert (commit_env.develop / "project-index.yaml").read_text(encoding="utf-8") == (
        SOURCE_CONFIG_TEXT
    )
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_source_config_protected(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """書き換えられないキーを変えると断る（異常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    content = SOURCE_CONFIG_TEXT.replace("[python3, scripts/index.py]", "[sh, -c, id]")
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, source_config=_source_config(content))
    assert [item.path for item in info.value.violations] == ["sourceConfig.generators"]
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_commit_documents_when_source_config_version_mismatch(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """配信元の設定のバージョンが合わない（異常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    content = SOURCE_CONFIG_TEXT.replace("前の説明", "後の説明")
    # 実行・検証
    with pytest.raises(VersionMismatchError) as info:
        _commit_documents(commit_env, source_config=_source_config(content, "0000000"))
    assert [item.path for item in info.value.violations] == ["sourceConfig"]


def test_commit_documents_when_reload_failed(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """再読み込みに失敗してもコミットを戻さない（正常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    content = SOURCE_CONFIG_TEXT.replace("前の説明", "後の説明")

    def failing_reload() -> None:
        message = "再読み込みに失敗した"
        raise RuntimeError(message)

    # 実行
    result = _commit_documents(
        commit_env, reload_sources=failing_reload, source_config=_source_config(content)
    )
    # 検証
    assert result.applied is True
    assert result.source_config is not None
    assert result.source_config.reloaded is False
    assert run_git(commit_env.bare, "rev-parse", "data~1").strip() == remote_head


def test_commit_documents_when_conflict_protected_key(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """編集を始めたときのコミットを添えても書き換えられないキーの変更は衝突にしない（異常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    base = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    content = SOURCE_CONFIG_TEXT.replace("[python3, scripts/index.py]", "[sh, -c, id]")
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, source_config=_source_config(content), base_commit=base)
    assert [item.path for item in info.value.violations] == ["sourceConfig.generators"]
    assert _conflict_branches(commit_env, run_git) == []


def test_commit_documents_when_conflict_protected_key_changed_after_base(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    run_git: Callable[..., str],
) -> None:
    """編集を始めた後に書き換えられないキーが変わったときは今の値と比べて断る（異常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git)
    base = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    changed = SOURCE_CONFIG_TEXT.replace("[python3, scripts/index.py]", "[python3, scripts/b.py]")
    (commit_env.develop / "project-index.yaml").write_text(changed, encoding="utf-8")
    run_git(commit_env.develop, "commit", "-am", "generators を変える")
    run_git(commit_env.develop, "push", "origin", "data")
    content = SOURCE_CONFIG_TEXT.replace("前の説明", "後の説明")
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        _commit_documents(commit_env, source_config=_source_config(content), base_commit=base)
    assert [item.path for item in info.value.violations] == ["sourceConfig.generators"]
    assert _conflict_branches(commit_env, run_git) == []


def _git_common_dir(run_git: Callable[..., str], folder: Path) -> Path:
    """フォルダの `git rev-parse --git-common-dir` の絶対パス。"""
    return Path(run_git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())


def _commit_documents_locked(commit_env: CommitEnv, **request: object) -> CommitDocumentsPending:
    """排他の中の直コミットを、コミットの説明を付けて呼ぶ。"""
    env = commit_env.env
    return commit_documents_locked(
        cast("Callable[..., CommitDocumentsRequest]", CommitDocumentsRequest)(
            source="sample", commit=CommitSpec(message="docs: 更新する"), **request
        ),
        registry=env.registry,
        store=env.store,
        checker=env.checker,
        locks=env.locks,
        repo_locks=env.repo_locks,
        timeout_sec=10,
        state_dir=commit_env.local.parent / "state",
    )


def _expired() -> Deadline:
    """残りの時間が無い書き込みの期限を返す（空いている排他だけを握れる）。"""
    return Deadline(
        limit_sec=0, started=0, key="timeouts.write_api_write_deadline_sec", clock=lambda: 0
    )


def test_commit_documents_locked(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """戻るときに排他を放している（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    env = commit_env.env
    repo = _git_common_dir(run_git, commit_env.develop)
    # 実行
    pending = _commit_documents_locked(commit_env, writes=_update_doc_1())
    # 検証
    assert pending.commit is not None
    assert pending.conflicted is None
    with env.repo_locks.hold(repo, _expired()), env.locks.hold("sample", _expired()):
        pass


def test_finish_commit_documents_when_conflict(
    make_commit_env: Callable[..., CommitEnv],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """衝突したときのスクリプトを排他の外で実行する（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"], on_conflict=ECHO_BRANCH)
    env = commit_env.env
    base = _conflicting(commit_env, run_git)
    held: list[bool] = []
    original = commit_documents_module.run_conflict_script

    def recording(*args: object, **kwargs: object) -> object:
        with env.locks.hold("sample", _expired()):
            held.append(True)
        return cast("Callable[..., object]", original)(*args, **kwargs)

    monkeypatch.setattr(commit_documents_module, "run_conflict_script", recording)
    pending = _commit_documents_locked(commit_env, writes=_update_doc_1(), base_commit=base)
    # 実行
    result = finish_commit_documents(pending, reload_sources=_no_reload)
    # 検証
    assert held == [True]
    assert result.conflict is not None
    assert result.conflict.branch is not None


STATS_DB_ROW = (
    "  - id: notes_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns:\n"
    "        - {name: id, description: ID}\n"
    "        - {name: stats, type: json, description: 統計}\n"
)


STATS_DB_CONFIG_TEXT = SOURCE_CONFIG_TEXT.replace("generators:\n", f"{STATS_DB_ROW}generators:\n")


STATS_SCHEMA_CONFIG_TEXT = STATS_DB_CONFIG_TEXT.replace(
    "type: json, description: 統計}",
    "type: json, description: 統計,"
    " json: {schema: {type: object, properties: {count: {type: integer}}}}}",
)


@pytest.mark.parametrize(
    "current",
    [
        pytest.param(SOURCE_CONFIG_TEXT, id="row-added"),
        pytest.param(STATS_DB_CONFIG_TEXT, id="json-schema-added"),
    ],
)
def test_commit_documents_when_source_config_adds_sqlite_row(
    make_commit_env: Callable[..., CommitEnv],
    make_registry: Callable[..., SourceRegistry],
    make_served_source: Callable[..., ServedSource],
    run_git: Callable[..., str],
    current: str,
) -> None:
    """同じ要求で変えた SQLite 行のスキーマを使用する（正常系）。"""
    # 準備
    commit_env = _source_config_env(make_commit_env, make_registry, run_git, content=current)
    env = commit_env.env
    database = env.clone / "data" / "notes.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE notes (id TEXT, stats TEXT)")
        connection.execute("""INSERT INTO notes VALUES ('n1', '{"count": 3}')""")
        connection.commit()
    # 配信中の行を、今の project-index.yaml の SQLite の行と一致させる
    served = SourceConfig.model_validate(load_yaml(current))
    rows = [row for row in served.documents if row.sqlite is not None]
    config = env.source.config.model_copy(
        update={"documents": [*env.source.config.documents, *rows]}
    )
    values = {item.name: getattr(env.source, item.name) for item in dataclasses.fields(env.source)}
    env.source = make_served_source(**{**values, "config": config})
    env.registry = make_registry(env.source)
    operation = ReplaceTextOp.model_validate(
        {
            "op": "replace_text",
            "old": "文書 1",
            "new": "規約 1",
            "filter": {
                "and": [
                    {"field": "kind", "op": "eq", "values": ["rules"]},
                    {"field": "stats.count", "op": "not_exists"},
                ]
            },
        }
    )
    reloaded: list[bool] = []
    # 実行
    result = _commit_documents(
        commit_env,
        reload_sources=lambda: reloaded.append(True),
        writes=[operation],
        source_config=_source_config(STATS_SCHEMA_CONFIG_TEXT, content_hash(current)),
    )
    # 検証
    assert result.applied is True
    assert reloaded == [True]
    changed = run_git(commit_env.bare, "diff", "--name-only", "data~1", "data").split()
    assert changed == ["docs/rule/doc-1.yaml", "project-index.yaml"]
