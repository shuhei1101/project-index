from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pytest

from project_index.features.access import service as access_service
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.seen.store import SeenStore
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.validation.service import DocumentChecker
from project_index.features.write.commit_target import write_lock_keys
from project_index.features.write.locks import RepositoryLocks, SourceLocks, WriteLockKeys
from project_index.features.write.operations import (
    Operation,
    UpdateOp,
)
from project_index.features.write.service import delete_docs, write_docs
from project_index.features.write.types import (
    CommitDocumentsRequest,
    CommitSpec,
    DeleteRequest,
    DeleteResult,
    DeleteTarget,
    WriteRequest,
    WriteResult,
)
from project_index.shared.hashing import content_hash

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from project_index.features.settings.types import OnConflictScript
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
        self, now: datetime | None = None, limits: CallLimits | None = None, **request: Any
    ) -> WriteResult:
        # 期限を渡すテストだけ `limits` を渡す
        extra: dict[str, Any] = {} if limits is None else {"limits": limits}
        return write_docs(
            WriteRequest(cwd=str(self.workplace or self.worktree), **request),
            registry=self.registry,
            store=self.store,
            checker=self.checker,
            seen=self.seen,
            locks=self.locks,
            repo_locks=self.repo_locks,
            timeout_sec=10,
            now=now,
            **extra,
        )

    def delete(self, limits: CallLimits | None = None, **request: Any) -> DeleteResult:
        # 期限を渡すテストだけ `limits` を渡す
        extra: dict[str, Any] = {} if limits is None else {"limits": limits}
        return delete_docs(
            DeleteRequest(cwd=str(self.worktree), **request),
            registry=self.registry,
            store=self.store,
            checker=self.checker,
            locks=self.locks,
            repo_locks=self.repo_locks,
            timeout_sec=10,
            **extra,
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

    def keep_source(source: ServedSource, _root: Path) -> ServedSource:
        # 配信元はメモリ上の設定で作るため、ワークツリーの設定の再読み込みは受け取った配信元のまま返す
        return source

    monkeypatch.setattr(access_service, "load_source_at", keep_source)

    def _make(
        files: dict[str, str] | None = None,
        *,
        tables: list[DocumentTable] | None = None,
        generators: list[ScriptEntry] | None = None,
        config_dir: str | None = None,
        **config_overrides: Any,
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


def _files_table() -> DocumentTable:
    """本文の直コミットを断る種類 files の `records`・`body_file` の行を返す。"""
    return DocumentTable(
        id="files",
        paths=["docs/files/index.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="path",
    )


def _update_doc_1() -> list[Operation]:
    """編集を始めたときの doc-1 のバージョンで doc-1 を書き換える操作。"""
    return [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "修正"}
        )
    ]


def _git_common_dir(run_git: Callable[..., str], folder: Path) -> Path:
    """フォルダの `git rev-parse --git-common-dir` の絶対パス。"""
    return Path(run_git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())


def test_write_lock_keys(make_commit_env: Callable[..., CommitEnv]) -> None:
    """コミットするブランチでないワークツリーへの書き込みは配信元だけ（正常系）。"""
    # 準備
    commit_env = make_commit_env()
    env = commit_env.env
    other = env.clone / ".claude" / "worktrees" / "x"
    request = WriteRequest(
        cwd=str(other),
        operations=[UpdateOp(op="update", id="doc-1", set={"name": "変える"})],
    )
    # 実行
    keys = write_lock_keys(request, registry=env.registry)
    # 検証
    assert keys == WriteLockKeys(repo=None, source_id="sample")


def test_write_lock_keys_when_commit_branch(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """コミットするブランチのワークツリーへの書き込みはリポジトリも握る（正常系）。"""
    # 準備
    commit_env = make_commit_env()
    request = WriteRequest(
        cwd=str(commit_env.develop),
        operations=[UpdateOp(op="update", id="doc-1", set={"name": "変える"})],
    )
    # 実行
    keys = write_lock_keys(request, registry=commit_env.env.registry)
    # 検証
    assert keys == WriteLockKeys(
        repo=_git_common_dir(run_git, commit_env.develop), source_id="sample"
    )


def test_write_lock_keys_when_commit(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """直コミットは直コミットの計画のリポジトリ（正常系）。"""
    # 準備
    commit_env = make_commit_env(write_api_kinds=["rules"])
    env = commit_env.env
    delete = DeleteRequest(
        cwd=str(env.worktree),
        targets=[DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1))],
        source="sample",
        commit=CommitSpec(message="docs: 削除する"),
    )
    documents = CommitDocumentsRequest(
        source="sample",
        commit=CommitSpec(message="docs: 更新する"),
        writes=_update_doc_1(),
    )
    expected = WriteLockKeys(repo=_git_common_dir(run_git, commit_env.develop), source_id="sample")
    # 実行
    delete_keys = write_lock_keys(delete, registry=env.registry)
    documents_keys = write_lock_keys(documents, registry=env.registry)
    # 検証
    assert delete_keys == expected
    assert documents_keys == expected
