from __future__ import annotations

import sys
import textwrap
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.access import service as access_service
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.search.types import Condition
from project_index.features.seen.store import SeenStore
from project_index.features.seen.types import SessionKey
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.validation.markdown import MarkdownCheck, UncheckedKey
from project_index.features.validation.service import DocumentChecker
from project_index.features.write import check_state as check_state_module
from project_index.features.write import dispatch as dispatch_module
from project_index.features.write import rename_referrers as rename_referrers_module
from project_index.features.write import session as session_module
from project_index.features.write.locks import RepositoryLocks, SourceLocks
from project_index.features.write.operations import (
    CreateOp,
    Operation,
    RenameOp,
    ReplaceOp,
    ReplaceTextOp,
    TextEdit,
    UpdateOp,
)
from project_index.features.write.service import delete_docs, write_docs
from project_index.features.write.types import (
    CommitSpec,
    DeleteRequest,
    DeleteResult,
    DeleteTarget,
    ReferenceChange,
    WriteRequest,
    WriteResult,
)
from project_index.shared.commit_errors import (
    DirectCommitGeneratorError,
    DirectCommitNotPermittedError,
)
from project_index.shared.deadline import CallLimits, Deadline
from project_index.shared.errors import (
    DeleteNotAllowedError,
    DocumentReferencedError,
    InvalidArgumentError,
    ValidationFailedError,
    VersionMismatchError,
    Violation,
    WriteDeadlineExceededError,
)
from project_index.shared.hashing import content_hash, value_hash
from tests.conftest import dig, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ruamel.yaml.comments import CommentedMap

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.settings.types import OnConflictScript
    from project_index.shared.child_process import ScriptResult
    from project_index.shared.json_types import YamlObject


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


UNINDENTED_DOC = (
    "id: doc-1\nname: 文書 1\nitems:\n- key: k1\n  label: 名称 1\n- key: k2\n  label: 名称 2\n"
)


@pytest.mark.parametrize(
    "operation",
    [
        UpdateOp(
            op="update",
            id="doc-1",
            expected_version=content_hash(UNINDENTED_DOC),
            add_to={"items": [{"key": "k3", "label": "名称 3"}]},
        ),
        ReplaceOp(
            op="replace",
            id="doc-1",
            expected_version=content_hash(UNINDENTED_DOC),
            data={
                "id": "doc-1",
                "name": "文書 1",
                "items": [
                    {"key": "k1", "label": "名称 1"},
                    {"key": "k2", "label": "名称 2"},
                    {"key": "k3", "label": "名称 3"},
                ],
            },
        ),
    ],
    ids=["add_to", "replace"],
)
def test_write_docs_when_indent_preserved(
    make_env: Callable[..., WriteEnv], operation: Operation
) -> None:
    """元のファイルの配列の字下げを保つ（正常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-1.yaml": UNINDENTED_DOC,
            "docs/rule/doc-2.yaml": DOC_2,
            "schemas/rule.schema.yaml": SCHEMA,
        }
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    text = (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert text == UNINDENTED_DOC + "- key: k3\n  label: 名称 3\n"
    assert result.results[0].diff == "+ - key: k3\n+   label: 名称 3"


def test_write_docs_when_records_indent_preserved(make_env: Callable[..., WriteEnv]) -> None:
    """`records` への追加で管理用の YAML の配列の字下げを保つ（正常系）。"""
    # 準備
    notes = "items:\n- id: n1\n  path: n1.md\n"
    files = {**_notes_files(), "notes/index.yaml": notes}
    env = make_env(files, tables=[_notes_table(), _rules_table()])
    operation = CreateOp(
        op="create", kind="notes", data={"id": "n2", "path": "n2.md", "@body": "# n2\n"}
    )
    # 実行
    env.write(operations=[operation])
    # 検証
    text = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert text == notes + "- id: n2\n  path: n2.md\n"


def test_write_docs(make_env: Callable[..., WriteEnv], run_git: Callable[..., str]) -> None:
    """ワークツリーへの部分更新（正常系）。"""
    # 準備
    env = make_env()
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "新しい名前"}
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    changed = (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert result.applied is True
    assert result.results[0].status == "updated"
    assert changed == "id: doc-1\nname: 新しい名前\n"
    assert (env.clone / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert run_git(env.worktree, "rev-list", "--count", "HEAD").strip() == "1"


def test_write_docs_when_create(make_env: Callable[..., WriteEnv]) -> None:
    """ID を作って生成を動かす（正常系）。"""
    # 準備
    code = "import pathlib, sys; pathlib.Path('index.log').open('a').write('ran\\n')"
    generators = [ScriptEntry(id="index", run=[sys.executable, "-c", code])]
    table = DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        after_write=["index"],
    )
    env = make_env(tables=[table], generators=generators, ids_format="{kind}-{slug}")
    operation = CreateOp(op="create", kind="rules", data={"name": "Doc Three"})
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "created"
    assert result.results[0].id == "rules-doc-three"
    assert (env.worktree / "docs/rule/rules-doc-three.yaml").exists()
    assert (env.worktree / "index.log").read_text(encoding="utf-8") == "ran\n"


def test_write_docs_when_create_with_new_path(make_env: Callable[..., WriteEnv]) -> None:
    """指定したパスに文書を作る（正常系）。"""
    # 準備
    table = DocumentTable(
        id="asset", paths=["chars/*/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    env = make_env(
        {"chars/c0/a0.yaml": "id: a0\nname: 既存\n", "schemas/rule.schema.yaml": SCHEMA},
        tables=[table],
    )
    operation = CreateOp(
        op="create",
        kind="asset",
        new_path="chars/c1/a1.yaml",
        data={"id": "a1", "name": "表情 1"},
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "created"
    assert result.results[0].id == "a1"
    assert (env.worktree / "chars/c1/a1.yaml").read_text(encoding="utf-8") == (
        "id: a1\nname: 表情 1\n"
    )


def test_write_docs_when_create_new_path_exists(make_env: Callable[..., WriteEnv]) -> None:
    """指定したパスが既にある（異常系）。"""
    # 準備
    table = DocumentTable(
        id="asset", paths=["chars/*/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    env = make_env(
        {"chars/c1/a1.yaml": "id: a1\nname: 既存\n", "schemas/rule.schema.yaml": SCHEMA},
        tables=[table],
    )
    operation = CreateOp(
        op="create",
        kind="asset",
        new_path="chars/c1/a1.yaml",
        data={"id": "a9", "name": "表情 9"},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].new_path"
    assert "は既にあります" in exc_info.value.violations[0].rule
    assert (env.worktree / "chars/c1/a1.yaml").read_text(encoding="utf-8") == (
        "id: a1\nname: 既存\n"
    )


ASPECT_COMMON = "items:\n  - id: c1\n    name: 共通\n"


ASPECT_EXTRA = "items:\n  - id: e1\n    name: 追加先\n"


def _aspects_table() -> DocumentTable:
    """`aspects/common.yaml`・`aspects/*.yaml` に要素を持つ `records` の行。"""
    return DocumentTable(
        id="aspect",
        paths=["aspects/common.yaml", "aspects/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
    )


def test_write_docs_when_create_records_with_new_path(make_env: Callable[..., WriteEnv]) -> None:
    """records を持つ行で、指定した管理用の YAML の配列の末尾へ要素を追加する（正常系）。"""
    # 準備
    env = make_env(
        {
            "aspects/common.yaml": ASPECT_COMMON,
            "aspects/extra.yaml": ASPECT_EXTRA,
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_aspects_table()],
    )
    operation = CreateOp(
        op="create",
        kind="aspect",
        new_path="aspects/extra.yaml",
        data={"id": "e2", "name": "追加"},
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "created"
    assert result.results[0].id == "e2"
    assert (env.worktree / "aspects/extra.yaml").read_text(encoding="utf-8") == (
        "items:\n  - id: e1\n    name: 追加先\n  - id: e2\n    name: 追加\n"
    )
    assert (env.worktree / "aspects/common.yaml").read_text(encoding="utf-8") == ASPECT_COMMON


def test_write_docs_when_create_records_new_path_missing(
    make_env: Callable[..., WriteEnv],
) -> None:
    """records を持つ行で、指定した管理用の YAML が無い（異常系）。"""
    # 準備
    env = make_env(
        {
            "aspects/common.yaml": ASPECT_COMMON,
            "aspects/extra.yaml": ASPECT_EXTRA,
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_aspects_table()],
    )
    operation = CreateOp(
        op="create",
        kind="aspect",
        new_path="aspects/none.yaml",
        data={"id": "n1", "name": "無い"},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].new_path"
    assert "がありません" in exc_info.value.violations[0].rule
    assert not (env.worktree / "aspects/none.yaml").exists()
    assert (env.worktree / "aspects/common.yaml").read_text(encoding="utf-8") == ASPECT_COMMON
    assert (env.worktree / "aspects/extra.yaml").read_text(encoding="utf-8") == ASPECT_EXTRA


DEFINITION_SCHEMA = (
    "title: definition\ntype: object\nadditionalProperties: false\n"
    "required: [name]\nproperties:\n  name:\n    type: string\n"
)


ASSET_SCHEMA = (
    "title: asset\ntype: object\nrequired: [id, name]\n"
    "properties:\n  id:\n    type: string\n  name:\n    type: string\n"
)


def _definition_table() -> DocumentTable:
    """`chars/*/definition.yaml` の、ID の列を持たないスキーマの種類の行。"""
    return DocumentTable(
        id="definition",
        paths=["chars/*/definition.yaml"],
        schema_path="schemas/definition.schema.yaml",
    )


def test_write_docs_when_create_with_new_path_as_id(make_env: Callable[..., WriteEnv]) -> None:
    """ID の列を持たない種類の文書を、new_path を ID にして作る（正常系）。"""
    # 準備
    env = make_env(
        {"schemas/definition.schema.yaml": DEFINITION_SCHEMA},
        tables=[_definition_table()],
        ids_format="{kind}-{slug}",
    )
    operation = CreateOp(
        op="create",
        kind="definition",
        new_path="chars/c1/./definition.yaml",
        data={"name": "茜"},
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "created"
    assert result.results[0].id == "chars/c1/definition.yaml"
    assert (env.worktree / "chars/c1/definition.yaml").read_text(encoding="utf-8") == ("name: 茜\n")


def test_write_docs_when_create_with_new_path_id_column_in_schema(
    make_env: Callable[..., WriteEnv],
) -> None:
    """スキーマが ID の列を持つ種類とスキーマを持たない種類は、ids.format で ID を作る（正常系）。"""
    # 準備
    tables = [
        DocumentTable(
            id="asset", paths=["chars/*/*.yaml"], schema_path="schemas/asset.schema.yaml"
        ),
        DocumentTable(id="loose", paths=["loose/*/*.yaml"], schema_path=None),
    ]
    env = make_env(
        {"schemas/asset.schema.yaml": ASSET_SCHEMA},
        tables=tables,
        ids_format="{kind}-{slug}",
    )
    operations = [
        CreateOp(op="create", kind="asset", new_path="chars/c1/a1.yaml", data={"name": "Doc A"}),
        CreateOp(op="create", kind="loose", new_path="loose/c1/b1.yaml", data={"name": "Doc B"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert [item.status for item in result.results] == ["created", "created"]
    assert [item.id for item in result.results] == ["asset-doc-a", "loose-doc-b"]
    assert (env.worktree / "chars/c1/a1.yaml").read_text(encoding="utf-8") == (
        "name: Doc A\nid: asset-doc-a\n"
    )
    assert (env.worktree / "loose/c1/b1.yaml").read_text(encoding="utf-8") == (
        "name: Doc B\nid: loose-doc-b\n"
    )


COMPOSED_SCHEMA = (
    "title: composed\ntype: object\n"
    "allOf:\n  - required: [id]\n    properties:\n      id:\n        type: string\n"
    "properties:\n  name:\n    type: string\n"
)


def test_write_docs_when_create_with_new_path_composed_schema(
    make_env: Callable[..., WriteEnv],
) -> None:
    """最上位でスキーマを合成する種類と properties を持たない種類は、ids.format で ID を作る（正常系）。"""
    # 準備
    tables = [
        DocumentTable(
            id="composed", paths=["chars/*/*.yaml"], schema_path="schemas/composed.schema.yaml"
        ),
        DocumentTable(id="plain", paths=["plain/*/*.yaml"], schema_path="schemas/rule.schema.yaml"),
    ]
    env = make_env(
        {"schemas/composed.schema.yaml": COMPOSED_SCHEMA, "schemas/rule.schema.yaml": SCHEMA},
        tables=tables,
        ids_format="{kind}-{slug}",
    )
    operations = [
        CreateOp(op="create", kind="composed", new_path="chars/c1/a1.yaml", data={"name": "Doc A"}),
        CreateOp(op="create", kind="plain", new_path="plain/c1/b1.yaml", data={"name": "Doc B"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert [item.status for item in result.results] == ["created", "created"]
    assert [item.id for item in result.results] == ["composed-doc-a", "plain-doc-b"]
    assert (env.worktree / "chars/c1/a1.yaml").read_text(encoding="utf-8") == (
        "name: Doc A\nid: composed-doc-a\n"
    )
    assert (env.worktree / "plain/c1/b1.yaml").read_text(encoding="utf-8") == (
        "name: Doc B\nid: plain-doc-b\n"
    )


MERGED_SCHEMA = (
    "$ref: '#/$defs/base'\n"
    "properties:\n  name:\n    minLength: 1\n"
    "unevaluatedProperties: false\n"
    "$defs:\n  base:\n    type: object\n    required: [name]\n"
    "    properties:\n      name:\n        type: string\n"
)


KEPT_SCHEMA = (
    "$ref: '#/$defs/base'\n"
    "minProperties: 2\n"
    "$defs:\n  base:\n    type: object\n    minProperties: 1\n"
    "    properties:\n      name:\n        type: string\n"
)


def test_write_docs_when_create_with_new_path_merged_ref(
    make_env: Callable[..., WriteEnv],
) -> None:
    """最上位の `$ref` と同じ階層にキーを持つ種類の、`new_path` つきの `create` の ID（正常系）。"""
    # 準備
    tables = [
        DocumentTable(
            id="merged", paths=["merged/*/*.yaml"], schema_path="schemas/merged.schema.yaml"
        ),
        DocumentTable(id="kept", paths=["kept/*/*.yaml"], schema_path="schemas/kept.schema.yaml"),
    ]
    env = make_env(
        {"schemas/merged.schema.yaml": MERGED_SCHEMA, "schemas/kept.schema.yaml": KEPT_SCHEMA},
        tables=tables,
        ids_format="{kind}-{slug}",
    )
    operations = [
        CreateOp(op="create", kind="merged", new_path="merged/c1/a1.yaml", data={"name": "Doc A"}),
        CreateOp(op="create", kind="kept", new_path="kept/c1/b1.yaml", data={"name": "Doc B"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert [item.status for item in result.results] == ["created", "created"]
    assert [item.id for item in result.results] == ["merged/c1/a1.yaml", "kept-doc-b"]
    assert (env.worktree / "merged/c1/a1.yaml").read_text(encoding="utf-8") == "name: Doc A\n"
    assert (env.worktree / "kept/c1/b1.yaml").read_text(encoding="utf-8") == (
        "name: Doc B\nid: kept-doc-b\n"
    )


def test_write_docs_when_create_with_new_path_id_exists(
    make_env: Callable[..., WriteEnv],
) -> None:
    """new_path を ID にした文書が既にある（異常系）。"""
    # 準備
    tables = [
        DocumentTable(
            id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
        ),
        _definition_table(),
    ]
    env = make_env(
        {
            "docs/rule/x.yaml": "id: chars/c1/definition.yaml\nname: 同じ ID\n",
            "schemas/rule.schema.yaml": SCHEMA,
            "schemas/definition.schema.yaml": DEFINITION_SCHEMA,
        },
        tables=tables,
    )
    operation = CreateOp(
        op="create",
        kind="definition",
        new_path="chars/c1/definition.yaml",
        data={"name": "茜"},
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].id"
    assert "chars/c1/definition.yaml は既にあります" in exc_info.value.violations[0].rule
    assert not (env.worktree / "chars/c1/definition.yaml").exists()


RULE_ITEM_SCHEMA = (
    "title: rule-item\ntype: object\nadditionalProperties: false\nrequired: [name]\n"
    "properties:\n  name:\n    type: string\n  path:\n    type: string\n"
)


def _records_schema(records: str, item_schema: str) -> str:
    """要素のスキーマを `records` のキーの配列に当てる、管理用の YAML のスキーマを返却する。"""
    items = textwrap.indent(item_schema, " " * 6)
    return f"type: object\nproperties:\n  {records}:\n    type: array\n    items:\n{items}"


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"ids_format": "{kind}-{slug}"}, id="with-ids-format"),
        pytest.param({}, id="without-ids-format"),
    ],
)
def test_write_docs_when_create_records_without_id_key(
    make_env: Callable[..., WriteEnv], overrides: dict[str, object]
) -> None:
    """要素のスキーマが ID の列を持たない records の種類に、ID を加えずに要素を追加する（正常系）。"""
    # 準備
    table = DocumentTable(
        id="rule_index",
        paths=["rules.yaml", "rules/*.yaml"],
        schema_path="schemas/rule-item.schema.yaml",
        records="rules",
    )
    env = make_env(
        {
            "rules.yaml": "rules:\n  - name: 既存\n",
            "rules/extra.yaml": "rules: []\n",
            "schemas/rule-item.schema.yaml": _records_schema("rules", RULE_ITEM_SCHEMA),
        },
        tables=[table],
        **overrides,
    )
    operations = [
        CreateOp(op="create", kind="rule_index", data={"name": "Rule A"}),
        CreateOp(op="create", kind="rule_index", data={"name": "Rule B"}),
        CreateOp(
            op="create", kind="rule_index", new_path="rules/extra.yaml", data={"name": "Rule C"}
        ),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert [item.status for item in result.results] == ["created", "created", "created"]
    assert [item.id for item in result.results] == [
        "rules.yaml#1",
        "rules.yaml#2",
        "rules/extra.yaml#0",
    ]
    assert load_yaml((env.worktree / "rules.yaml").read_text(encoding="utf-8")) == {
        "rules": [{"name": "既存"}, {"name": "Rule A"}, {"name": "Rule B"}]
    }
    assert load_yaml((env.worktree / "rules/extra.yaml").read_text(encoding="utf-8")) == {
        "rules": [{"name": "Rule C"}]
    }


def test_write_docs_when_create_records_without_id_key_body_file(
    make_env: Callable[..., WriteEnv],
) -> None:
    """ID の列を持たず本文のファイルを指す要素の ID は、本文のファイルのパスになる（正常系）。"""
    # 準備
    table = DocumentTable(
        id="memo",
        paths=["memo/files.yaml"],
        schema_path="schemas/rule-item.schema.yaml",
        records="files",
        body_file="path",
    )
    env = make_env(
        {
            "memo/files.yaml": "files: []\n",
            "schemas/rule-item.schema.yaml": _records_schema("files", RULE_ITEM_SCHEMA),
        },
        tables=[table],
    )
    operation = CreateOp(
        op="create", kind="memo", data={"name": "メモ 1", "path": "m1.md", "@body": "# メモ\n"}
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "created"
    assert result.results[0].id == "memo/m1.md"
    assert (env.worktree / "memo/m1.md").read_text(encoding="utf-8") == "# メモ\n"
    assert load_yaml((env.worktree / "memo/files.yaml").read_text(encoding="utf-8")) == {
        "files": [{"name": "メモ 1", "path": "m1.md"}]
    }


def test_write_docs_when_create_records_id_column_in_schema(
    make_env: Callable[..., WriteEnv],
) -> None:
    """要素のスキーマが ID の列を持つ種類と、最上位で合成する種類は、ids.format で ID を作る（正常系）。"""
    # 準備
    tables = [
        DocumentTable(
            id="asset",
            paths=["assets.yaml"],
            schema_path="schemas/asset.schema.yaml",
            records="items",
        ),
        DocumentTable(
            id="composed",
            paths=["composed.yaml"],
            schema_path="schemas/composed.schema.yaml",
            records="items",
        ),
    ]
    env = make_env(
        {
            "assets.yaml": "items: []\n",
            "composed.yaml": "items: []\n",
            "schemas/asset.schema.yaml": _records_schema("items", ASSET_SCHEMA),
            "schemas/composed.schema.yaml": _records_schema("items", COMPOSED_SCHEMA),
        },
        tables=tables,
        ids_format="{kind}-{slug}",
    )
    operations = [
        CreateOp(op="create", kind="asset", data={"name": "Doc A"}),
        CreateOp(op="create", kind="composed", data={"name": "Doc B"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert [item.status for item in result.results] == ["created", "created"]
    assert [item.id for item in result.results] == ["asset-doc-a", "composed-doc-b"]
    assert load_yaml((env.worktree / "assets.yaml").read_text(encoding="utf-8")) == {
        "items": [{"name": "Doc A", "id": "asset-doc-a"}]
    }
    assert load_yaml((env.worktree / "composed.yaml").read_text(encoding="utf-8")) == {
        "items": [{"name": "Doc B", "id": "composed-doc-b"}]
    }


def test_write_docs_when_dry_run(make_env: Callable[..., WriteEnv]) -> None:
    """試しに書く（正常系）。"""
    # 準備
    env = make_env()
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "試し"}
    )
    # 実行
    result = env.write(operations=[operation], dry_run=True)
    # 検証
    assert result.applied is False
    assert result.results[0].diff
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


def test_write_docs_when_partial(make_env: Callable[..., WriteEnv]) -> None:
    """一部だけ書く（正常系）。"""
    # 準備
    env = make_env()
    operations = [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "通る"}
        ),
        UpdateOp(op="update", id="doc-2", expected_version=content_hash(DOC_2), unset=["name"]),
    ]
    # 実行
    result = env.write(operations=operations, atomic=False)
    # 検証
    assert [item.status for item in result.results] == ["updated", "failed"]
    assert result.results[1].errors
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") != DOC_1
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2


def test_write_docs_when_not_git(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
    make_target: Callable[..., Target],
) -> None:
    """Git 管理外の日時（正常系）。"""
    # 準備
    root = tmp_path / "memo"
    write_files(root, {})
    table = DocumentTable(id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml")
    source = make_served_source(
        id="memo", root=root, config=make_source_config(documents=[table]), scope_write=[str(root)]
    )
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    first = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
    second = datetime(2026, 10, 28, 11, 0, tzinfo=UTC)

    def write(operation: Operation, now: datetime) -> WriteResult:
        return write_docs(
            WriteRequest(cwd=str(root), operations=[operation]),
            registry=make_registry(source),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            seen=SeenStore(tmp_path / "seen.sqlite3", retention_days=7),
            locks=SourceLocks(),
            repo_locks=RepositoryLocks(),
            timeout_sec=10,
            now=now,
        )

    created = write(CreateOp(op="create", kind="rules", data={"id": "memo-1", "name": "M"}), first)
    version = created.results[0].version
    # 実行
    write(UpdateOp(op="update", id="memo-1", expected_version=version, set={"name": "M2"}), second)
    # 検証
    document = store.load(make_target(source)).documents[0]
    assert document.created == first
    assert document.updated == second


ITEM_1 = "id: i1\nname: I1\nrelated:\n  - to: m1\n    type: references\n"


MEMO_1 = "id: m1\nname: M1\n"


def test_write_docs_when_without_dates(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """日時を付けない種類（正常系）。"""
    # 準備
    root = tmp_path / "memo"
    write_files(root, {"items/i1.yaml": ITEM_1, "memos/m1.yaml": MEMO_1})
    items = DocumentTable(
        id="items",
        paths=["items/*.yaml"],
        schema_path="schemas/item.schema.yaml",
        write_dates=False,
    )
    memos = DocumentTable(
        id="memos", paths=["memos/*.yaml"], schema_path="schemas/memo.schema.yaml"
    )
    item_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"id": {"type": "string"}, "name": {"type": "string"}, "related": {}},
    }
    source = make_served_source(
        id="memo",
        root=root,
        config=make_source_config(documents=[items, memos]),
        scope_write=[str(root)],
        schemas={"items": item_schema, "memos": {"type": "object"}},
    )
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    now = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)

    def write(operation: Operation) -> WriteResult:
        return write_docs(
            WriteRequest(cwd=str(root), operations=[operation]),
            registry=make_registry(source),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            seen=SeenStore(tmp_path / "seen.sqlite3", retention_days=7),
            locks=SourceLocks(),
            repo_locks=RepositoryLocks(),
            timeout_sec=10,
            now=now,
        )

    # 実行
    created = write(CreateOp(op="create", kind="items", data={"id": "i2", "name": "I2"}))
    updated = write(
        UpdateOp(op="update", id="i1", expected_version=content_hash(ITEM_1), set={"name": "I1b"})
    )
    replaced = write(
        ReplaceOp(
            op="replace",
            id="i1",
            expected_version=updated.results[0].version,
            data={"id": "i1", "name": "I1c", "related": [{"to": "m1", "type": "references"}]},
        )
    )
    renamed = write(
        RenameOp(op="rename", id="i1", expected_version=replaced.results[0].version, new_id="i3")
    )
    memo_renamed = write(
        RenameOp(op="rename", id="m1", expected_version=content_hash(MEMO_1), new_id="m2")
    )
    text_replaced = write(
        ReplaceTextOp(
            op="replace_text",
            filter=Condition(field="kind", op="eq", values=["items"]),
            old="I1c",
            new="I1d",
        )
    )
    # 検証
    assert [r.results[0].status for r in (created, updated, replaced)] == [
        "created",
        "updated",
        "replaced",
    ]
    assert renamed.results[0].status == "renamed"
    assert memo_renamed.results[0].status == "renamed"
    assert text_replaced.results[0].status == "updated"
    item_texts = [
        path.read_text(encoding="utf-8") for path in sorted((root / "items").glob("*.yaml"))
    ]
    assert [("created:" in text, "updated:" in text) for text in item_texts] == [
        (False, False),
        (False, False),
    ]
    assert "updated: '2026-11-18T10:00:00+00:00'" in (root / "memos/m2.yaml").read_text(
        encoding="utf-8"
    )


CONTENT_DOC_1 = (
    "# 文書 1 のコメント\n"
    "id: doc-1\n"
    "name: '文書 1: 本文で置き換え'  # 引用符で囲んだ値\n"
    "summary: |\n"
    "  1 行目\n"
    "  2 行目\n"
)


def test_write_docs_when_replace_content(make_env: Callable[..., WriteEnv]) -> None:
    """本文の文字列で置き換える（正常系）。"""
    # 準備
    env = make_env()
    operation = ReplaceOp(
        op="replace", id="doc-1", expected_version=content_hash(DOC_1), content=CONTENT_DOC_1
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert result.results[0].status == "replaced"
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == CONTENT_DOC_1
    assert result.results[0].version == content_hash(CONTENT_DOC_1)


def test_write_docs_when_replace_content_not_git(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
    make_target: Callable[..., Target],
) -> None:
    """Git 管理外の配信元で本文の文字列に日時を付ける（正常系）。"""
    # 準備
    root = tmp_path / "memo"
    write_files(root, {})
    table = DocumentTable(id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml")
    source = make_served_source(
        id="memo", root=root, config=make_source_config(documents=[table]), scope_write=[str(root)]
    )
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    first = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    second = datetime(2026, 12, 11, 11, 0, tzinfo=UTC)
    content = "# メモのコメント\nid: memo-1\nname: M2  # 名前\n"

    def write(operation: Operation, now: datetime) -> WriteResult:
        return write_docs(
            WriteRequest(cwd=str(root), operations=[operation]),
            registry=make_registry(source),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            seen=SeenStore(tmp_path / "seen.sqlite3", retention_days=7),
            locks=SourceLocks(),
            repo_locks=RepositoryLocks(),
            timeout_sec=10,
            now=now,
        )

    created = write(CreateOp(op="create", kind="rules", data={"id": "memo-1", "name": "M"}), first)
    version = created.results[0].version
    # 実行
    write(ReplaceOp(op="replace", id="memo-1", expected_version=version, content=content), second)
    # 検証
    document = store.load(make_target(source)).documents[0]
    lines = (root / "docs/memo-1.yaml").read_text(encoding="utf-8").splitlines(keepends=True)
    assert document.created == first
    assert document.updated == second
    assert (
        "".join(line for line in lines if not line.startswith(("created:", "updated:"))) == content
    )


def test_write_docs_when_replace_content_unparseable(make_env: Callable[..., WriteEnv]) -> None:
    """YAML として読み込めない本文の文字列（異常系）。"""
    # 準備
    env = make_env()
    operation = ReplaceOp(
        op="replace",
        id="doc-1",
        expected_version=content_hash(DOC_1),
        content="id: doc-1\nname: 文書 1\nsummary: b: c\n",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].content"
    assert exc_info.value.violations[0].rule.startswith("YAML として読み込めない（3 行目 11 列目: ")
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


def test_write_docs_when_replace_content_schema(make_env: Callable[..., WriteEnv]) -> None:
    """スキーマに通らない本文の文字列（異常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-1.yaml": DOC_1,
            "docs/rule/doc-2.yaml": DOC_2,
            "schemas/rule.schema.yaml": "type: object\nrequired: [id, title]\n",
        }
    )
    operation = ReplaceOp(
        op="replace",
        id="doc-1",
        expected_version=content_hash(DOC_1),
        content="id: doc-1\nname: 文書 1\n",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].$"
    assert exc_info.value.violations[0].rule == "'title' is a required property"
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


def test_write_docs_when_replace_content_records(
    make_env: Callable[..., WriteEnv], make_target: Callable[..., Target]
) -> None:
    """`records` の行の文書への本文の文字列（異常系）。"""
    # 準備
    items = _items(0)
    env = make_env(
        {
            "docs/rule/doc-2.yaml": DOC_2,
            "items/index.yaml": items,
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_rules_table(), _items_table()],
    )
    target = make_target(env.source, base=env.worktree, worktree=env.worktree)
    document = env.store.get(target, ["i1"])[0]
    operation = ReplaceOp(
        op="replace",
        id="i1",
        expected_version=document.version,
        content="id: i1\nname: 要素 1b\n",
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].content"
    assert (env.worktree / "items/index.yaml").read_text(encoding="utf-8") == items


def test_write_docs_when_invalid(make_env: Callable[..., WriteEnv]) -> None:
    """検査に通らない（異常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-1.yaml": DOC_1,
            "docs/rule/doc-2.yaml": DOC_2,
            "schemas/rule.schema.yaml": (
                "title: rule\ntype: object\nrequired: [id, name]\n"
                "properties:\n  name:\n    type: string\n    title: 名前\n"
            ),
        }
    )
    operations = [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "通る"}
        ),
        UpdateOp(op="update", id="doc-2", expected_version=content_hash(DOC_2), unset=["name"]),
    ]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=operations)
    assert exc_info.value.violations[0].index == 1
    assert getattr(exc_info.value.violations[0], "schema", None) == {"title": "名前"}
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2


def test_write_docs_when_version_mismatch(
    make_env: Callable[..., WriteEnv], make_target: Callable[..., Target]
) -> None:
    """読んだ後に変わった（異常系）。"""
    # 準備
    env = make_env()
    target = make_target(env.source, base=env.worktree, worktree=env.worktree)
    document = env.store.get(target, ["doc-1"])[0]
    env.seen.mark_returned(SessionKey("s1"), "sample", "body", [document])
    edited = "id: doc-1\nname: 直接編集\n"
    (env.worktree / "docs/rule/doc-1.yaml").write_text(edited, encoding="utf-8")
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=document.version, set={"name": "後から"}
    )
    # 実行・検証
    with pytest.raises(VersionMismatchError) as exc_info:
        env.write(operations=[operation], session_id="s1")
    assert "+ name: 直接編集" in exc_info.value.diff
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == edited


def test_write_docs_when_too_many(make_env: Callable[..., WriteEnv]) -> None:
    """件数の上限（異常系）。"""
    # 準備
    env = make_env()
    operations = [
        UpdateOp(op="update", id="doc-1", expected_version="x", set={"name": "n"})
        for _ in range(51)
    ]
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        env.write(operations=operations)
    assert exc_info.value.violations[0].path == "operations"


def test_write_docs_when_metadata_mapped(make_env: Callable[..., WriteEnv]) -> None:
    """共通のキー名で元の列に書く（正常系）。"""
    # 準備
    decision = "id: d1\ntitle: 決定 1\n"
    files = {
        "decisions/d1.yaml": decision,
        "schemas/decision.schema.yaml": "title: decision\ntype: object\nrequired: [id, title]\n",
    }
    table = DocumentTable(
        id="decisions",
        paths=["decisions/*.yaml"],
        schema_path="schemas/decision.schema.yaml",
        metadata={"name": "title"},
    )
    env = make_env(files, tables=[table])
    operations = [
        UpdateOp(
            op="update",
            id="d1",
            expected_version=content_hash(decision),
            set={"name": "新しい名前"},
        ),
        CreateOp(op="create", kind="decisions", id="d2", data={"name": "決定 2"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    updated = (env.worktree / "decisions/d1.yaml").read_text(encoding="utf-8")
    created = (env.worktree / "decisions/d2.yaml").read_text(encoding="utf-8")
    assert [item.status for item in result.results] == ["updated", "created"]
    assert "title: 新しい名前" in updated
    assert "name:" not in updated
    assert "title: 決定 2" in created
    assert "name:" not in created


def test_write_docs_when_mdmark_warning(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Markdown の値に書き方の警告がある（異常系）。"""
    # 準備
    env = make_env()

    violation = Violation(path="body", rule="mdmark の diagram_invalid（3 行目）", fix="A")

    def _violations(document: Document) -> list[Violation]:
        return [violation] if document.id == "doc-2" else []

    def _fake(
        _checker: object,
        _target: object,
        items: Sequence[tuple[Document, object]],
        **_kwargs: object,
    ) -> list[MarkdownCheck]:
        return [
            MarkdownCheck(violations=_violations(document), unchecked=[]) for document, _ in items
        ]

    monkeypatch.setattr(check_state_module, "check_markdown_documents", _fake)
    operations = [
        UpdateOp(
            op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "通る"}
        ),
        UpdateOp(op="update", id="doc-2", expected_version=content_hash(DOC_2), set={"body": "x"}),
    ]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=operations)
    assert [violation.path for violation in exc_info.value.violations] == ["operations[1].body"]
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2


def test_write_docs_when_mdmark_unavailable(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """mdmark を使えない（正常系）。"""
    # 準備
    env = make_env()
    received: list[str | None] = []
    previous: list[object] = []

    def _fake(
        _checker: object,
        _target: object,
        items: Sequence[tuple[Document, object]],
        *,
        stopped: str | None,
        **_kwargs: object,
    ) -> list[MarkdownCheck]:
        received.append(stopped)
        previous.extend(data for _, data in items)
        unchecked = [UncheckedKey(path="body", reason="R")]
        return [MarkdownCheck(violations=[], unchecked=unchecked, stopped="R") for _ in items]

    monkeypatch.setattr(check_state_module, "check_markdown_documents", _fake)
    operations = [
        UpdateOp(op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"body": "x"}),
        UpdateOp(op="update", id="doc-2", expected_version=content_hash(DOC_2), set={"body": "y"}),
    ]
    # 実行
    result = env.write(operations=operations)
    # 検証
    assert result.applied is True
    assert [item.unchecked for item in result.results] == [
        [UncheckedKey(path="body", reason="R")],
        [UncheckedKey(path="body", reason="R")],
    ]
    assert received == [None]
    assert previous == [{"id": "doc-1", "name": "文書 1"}, {"id": "doc-2", "name": "文書 2"}]


NOTES = "items:\n  - id: n1\n    path: n1.md\n"


NOTE_1 = "# n1\n古い行\n"


def _notes_table() -> DocumentTable:
    """本文のファイルを持つ `records`・`body_file` の行を返す。"""
    return DocumentTable(
        id="notes",
        paths=["notes/index.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="path",
    )


def _notes_files() -> dict[str, str]:
    """本文のファイルを持つ行と、`body_file` を持たない行の文書を持つ配信元のファイルを返す。"""
    return {
        "notes/index.yaml": NOTES,
        "notes/n1.md": NOTE_1,
        "docs/rule/doc-1.yaml": DOC_1,
        "schemas/rule.schema.yaml": SCHEMA,
    }


def _rules_table() -> DocumentTable:
    """`body_file` を持たない行を返す。"""
    return DocumentTable(
        id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )


def test_write_docs_when_body_file(make_env: Callable[..., WriteEnv]) -> None:
    """本文のファイルの作成・一部の置き換え・全体の置き換え（正常系）。"""
    # 準備
    env = make_env(_notes_files(), tables=[_notes_table(), _rules_table()])
    n1_version = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])
    create = CreateOp(
        op="create", kind="notes", data={"id": "n2", "path": "n2.md", "@body": "本文\n"}
    )
    edit = UpdateOp(
        op="update",
        id="n1",
        expected_version=n1_version,
        text_edits=[TextEdit(field="@body", old="古い行", new="新しい行")],
    )
    # 実行
    created = env.write(operations=[create])
    tried = env.write(operations=[edit], dry_run=True)
    edited = env.write(operations=[edit])
    n2_version = created.results[0].version
    replaced = env.write(
        operations=[
            UpdateOp(
                op="update", id="n2", expected_version=n2_version, set={"@body": "置き換えた本文\n"}
            )
        ]
    )
    # 検証
    index = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert created.results[0].status == "created"
    assert "path: n2.md" in index
    assert "@body" not in index
    assert "@@ notes/n1.md" in (tried.results[0].diff or "")
    assert "新しい行" in (tried.results[0].diff or "")
    assert edited.results[0].status == "updated"
    assert edited.results[0].version == value_hash(
        [{"id": "n1", "path": "n1.md"}, "# n1\n新しい行\n"]
    )
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == "# n1\n新しい行\n"
    assert replaced.results[0].status == "updated"
    assert (env.worktree / "notes/n2.md").read_text(encoding="utf-8") == "置き換えた本文\n"


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("../../outside/n3.md", id="outside_source"),
        pytest.param("n1.md", id="existing_file"),
    ],
)
def test_write_docs_when_body_file_rejected(make_env: Callable[..., WriteEnv], path: str) -> None:
    """配信元の外・既にあるファイルを指す本文のファイル（異常系）。"""
    # 準備
    env = make_env(_notes_files(), tables=[_notes_table(), _rules_table()])
    operations = [
        CreateOp(op="create", kind="notes", data={"id": "n3", "path": path, "@body": "本文\n"}),
        CreateOp(op="create", kind="notes", data={"id": "n4", "path": "n4.md", "@body": "本文\n"}),
    ]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=operations)
    assert [(v.index, v.path) for v in exc_info.value.violations] == [(0, "operations[0].path")]
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == NOTES
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == NOTE_1
    assert not (env.worktree / "notes/n4.md").exists()
    assert not (env.clone.parent / "outside").exists()


@pytest.mark.parametrize(
    ("operation", "expected_path", "expected_fix"),
    [
        pytest.param(
            UpdateOp(
                op="update",
                id="doc-1",
                expected_version=content_hash(DOC_1),
                set={"@body": "x"},
            ),
            "operations[0].set.@body",
            "@body を除いてください",
            id="no_body_file",
        ),
        pytest.param(
            CreateOp(op="create", kind="notes", data={"id": "n2", "path": "n2.md"}),
            "operations[0].data.@body",
            "先に本文のファイルを作成",
            id="create_without_body",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="n1",
                expected_version=value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1]),
                set={"path": "other.md"},
            ),
            "operations[0].set.path",
            "今の値",
            id="body_file_column_changed",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="n1",
                expected_version=value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1]),
                unset=["@body"],
            ),
            "operations[0].unset",
            "unset から除いてください",
            id="unset_body",
        ),
    ],
)
def test_write_docs_when_body_not_accepted(
    make_env: Callable[..., WriteEnv], operation: Operation, expected_path: str, expected_fix: str
) -> None:
    """@body を受け付けない操作（異常系）。"""
    # 準備
    env = make_env(_notes_files(), tables=[_notes_table(), _rules_table()])
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        env.write(operations=[operation])
    assert [v.path for v in exc_info.value.violations] == [expected_path]
    assert expected_fix in exc_info.value.violations[0].fix
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == NOTES
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == NOTE_1
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


ABSENT_NOTES = "items:\n  - id: n1\n    path: n1.md\n  - id: n3\n  - id: n5\n"


def _absent_files() -> dict[str, str]:
    """本文のファイルを持つ要素 n1 と、持たない要素 n3・n5 を持つ配信元のファイルを返す。"""
    return {
        "notes/index.yaml": ABSENT_NOTES,
        "notes/n1.md": NOTE_1,
        "schemas/rule.schema.yaml": SCHEMA,
    }


def test_write_docs_when_body_file_absent(make_env: Callable[..., WriteEnv]) -> None:
    """本文のファイルを持たない要素の作成・更新・改名・本文の付与（正常系）。"""
    # 準備
    env = make_env(_absent_files(), tables=[_notes_table()])
    # 実行
    created = env.write(operations=[CreateOp(op="create", kind="notes", data={"id": "n4"})])
    after_create = sorted(path.name for path in (env.worktree / "notes").iterdir())
    titled = env.write(
        operations=[
            UpdateOp(
                op="update", id="n3", expected_version=value_hash({"id": "n3"}), set={"title": "t"}
            )
        ]
    )
    titled_index = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    bodied = env.write(
        operations=[
            UpdateOp(
                op="update",
                id="n3",
                expected_version=titled.results[0].version,
                set={"path": "n3.md", "@body": "本文\n"},
            )
        ]
    )
    before_rename = sorted(path.name for path in (env.worktree / "notes").iterdir())
    renamed = env.write(
        operations=[
            RenameOp(op="rename", id="n5", expected_version=value_hash({"id": "n5"}), new_id="n9")
        ]
    )
    # 検証
    index = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert created.results[0].status == "created"
    assert after_create == ["index.yaml", "n1.md"]
    assert "title: t" in titled_index
    assert bodied.results[0].status == "updated"
    assert "path: n3.md" in index
    assert (env.worktree / "notes/n3.md").read_text(encoding="utf-8") == "本文\n"
    assert "@@ notes/n3.md" in (bodied.results[0].diff or "")
    assert renamed.results[0].status == "renamed"
    assert "id: n9" in index
    assert sorted(path.name for path in (env.worktree / "notes").iterdir()) == before_rename


N3_VERSION = value_hash({"id": "n3"})


N1_VERSION = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])


@pytest.mark.parametrize(
    ("operation", "expected_path"),
    [
        pytest.param(
            CreateOp(op="create", kind="notes", data={"id": "n6", "@body": "x"}),
            "operations[0].data.path",
            id="create_body_only",
        ),
        pytest.param(
            UpdateOp(op="update", id="n3", expected_version=N3_VERSION, set={"@body": "x"}),
            "operations[0].set.path",
            id="update_body_only",
        ),
        pytest.param(
            UpdateOp(op="update", id="n3", expected_version=N3_VERSION, set={"path": "n3.md"}),
            "operations[0].set.@body",
            id="update_column_only",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="n3",
                expected_version=N3_VERSION,
                text_edits=[TextEdit(field="@body", old="a", new="b")],
            ),
            "operations[0].text_edits[0].field",
            id="text_edits_body",
        ),
        pytest.param(
            RenameOp(op="rename", id="n3", expected_version=N3_VERSION, new_path="notes/n3.md"),
            "operations[0].new_path",
            id="rename_new_path",
        ),
        pytest.param(
            UpdateOp(op="update", id="n1", expected_version=N1_VERSION, unset=["path"]),
            "operations[0].unset.path",
            id="unset_column",
        ),
        pytest.param(
            ReplaceOp(op="replace", id="n1", expected_version=N1_VERSION, data={"id": "n1"}),
            "operations[0].data.path",
            id="replace_without_column",
        ),
    ],
)
def test_write_docs_when_body_file_absent_rejected(
    make_env: Callable[..., WriteEnv], operation: Operation, expected_path: str
) -> None:
    """本文のファイルの有無を片方だけで切り替える操作（異常系）。"""
    # 準備
    env = make_env(_absent_files(), tables=[_notes_table()])
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        env.write(operations=[operation])
    assert [v.path for v in exc_info.value.violations] == [expected_path]
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == ABSENT_NOTES
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == NOTE_1
    assert not (env.worktree / "notes/n3.md").exists()


EXISTING_BODIES = {"notes/n6.md": "# n6\n", "notes/n7.md": "# n7\n", "notes/n8.md": "# n8\n"}


def test_write_docs_when_existing_body_file_adopted(make_env: Callable[..., WriteEnv]) -> None:
    """既にあるファイルを本文のファイルにする（正常系）。"""
    # 準備
    env = make_env({**_absent_files(), **EXISTING_BODIES}, tables=[_notes_table()])
    # 実行
    created = env.write(
        operations=[CreateOp(op="create", kind="notes", data={"id": "n6", "path": "n6.md"})]
    )
    updated = env.write(
        operations=[
            UpdateOp(op="update", id="n3", expected_version=N3_VERSION, set={"path": "n7.md"})
        ]
    )
    replaced = env.write(
        operations=[
            ReplaceOp(
                op="replace",
                id="n5",
                expected_version=value_hash({"id": "n5"}),
                data={"id": "n5", "path": "n8.md"},
            )
        ]
    )
    # 検証
    index = load_yaml((env.worktree / "notes/index.yaml").read_text(encoding="utf-8"))
    assert index["items"] == [
        {"id": "n1", "path": "n1.md"},
        {"id": "n3", "path": "n7.md"},
        {"id": "n5", "path": "n8.md"},
        {"id": "n6", "path": "n6.md"},
    ]
    assert created.results[0].status == "created"
    assert updated.results[0].status == "updated"
    assert replaced.results[0].status == "replaced"
    assert (env.worktree / "notes/n6.md").read_text(encoding="utf-8") == "# n6\n"
    assert (env.worktree / "notes/n7.md").read_text(encoding="utf-8") == "# n7\n"
    assert (env.worktree / "notes/n8.md").read_text(encoding="utf-8") == "# n8\n"
    assert "@@" not in (created.results[0].diff or "")
    assert "@@" not in (updated.results[0].diff or "")
    assert "@@" not in (replaced.results[0].diff or "")
    assert created.results[0].version == value_hash([{"id": "n6", "path": "n6.md"}, "# n6\n"])


@pytest.mark.parametrize(
    (
        "notes_index",
        "operations",
        "expected_index",
        "expected_rule",
        "expected_rule_kind",
        "expected_fix",
    ),
    [
        pytest.param(
            NOTES,
            [CreateOp(op="create", kind="notes", data={"id": "n10", "path": "n1.md"})],
            0,
            "n1",
            "n1",
            "どれでもないパス",
            id="body_file_of_other_element",
        ),
        pytest.param(
            NOTES,
            [CreateOp(op="create", kind="notes", data={"id": "n11", "path": "index.yaml"})],
            0,
            "notes",
            "管理用の YAML",
            "どれでもないパス",
            id="records_index",
        ),
        pytest.param(
            NOTES,
            [
                CreateOp(
                    op="create",
                    kind="notes",
                    data={"id": "n12", "path": "../docs/rule/doc-1.yaml"},
                )
            ],
            0,
            "doc-1",
            "doc-1",
            "どれでもないパス",
            id="file_of_document",
        ),
        pytest.param(
            NOTES,
            [
                CreateOp(
                    op="create", kind="notes", data={"id": "n13", "path": "n6.md", "@body": "x"}
                )
            ],
            0,
            "既にあります",
            "既にあります",
            "@body を除",
            id="body_with_existing_file",
        ),
        pytest.param(
            NOTES,
            [
                CreateOp(op="create", kind="notes", data={"id": "n6", "path": "n6.md"}),
                CreateOp(op="create", kind="notes", data={"id": "n14", "path": "n6.md"}),
            ],
            1,
            "n6",
            "n6",
            "どれでもないパス",
            id="adopted_in_same_call",
        ),
        pytest.param(
            "items: []\n",
            [CreateOp(op="create", kind="notes", data={"id": "n15", "path": "index.yaml"})],
            0,
            "notes",
            "管理用の YAML",
            "どれでもないパス",
            id="empty_records_index",
        ),
    ],
)
def test_write_docs_when_existing_body_file_rejected(
    make_env: Callable[..., WriteEnv],
    notes_index: str,
    operations: list[Operation],
    expected_index: int,
    expected_rule: str,
    expected_rule_kind: str,
    expected_fix: str,
) -> None:
    """既にあるファイルを本文のファイルにできない（異常系）。"""
    # 準備
    env = make_env(
        {**_notes_files(), "notes/index.yaml": notes_index, "notes/n6.md": "# n6\n"},
        tables=[_notes_table(), _rules_table()],
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=operations)
    violations = exc_info.value.violations
    assert [(v.index, v.path) for v in violations] == [
        (expected_index, f"operations[{expected_index}].path")
    ]
    assert expected_rule in violations[0].rule
    assert expected_rule_kind in violations[0].rule
    assert expected_fix in violations[0].fix
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == notes_index
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == NOTE_1
    assert (env.worktree / "notes/n6.md").read_text(encoding="utf-8") == "# n6\n"
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


GENERATE_SCRIPT = "print('generate')\n"


SKIPPED_DRAFT = "id: skip\nname: 除外\n"


def _drafts_table() -> DocumentTable:
    """`exclude[]` で `drafts/skip.yaml` を除外する行を返す。"""
    return DocumentTable(
        id="drafts",
        paths=["drafts/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        exclude=["drafts/skip.yaml"],
    )


@pytest.mark.parametrize(
    ("config_dir", "config_file", "script_file", "path", "expected_rule", "expected_file"),
    [
        pytest.param(
            None,
            "project-index.yaml",
            "scripts/generate.py",
            "../project-index.yaml",
            "配信元の設定",
            "project-index.yaml",
            id="config",
        ),
        pytest.param(
            None,
            "project-index.yaml",
            "scripts/generate.py",
            "../scripts/generate.py",
            "generators[generate]",
            "scripts/generate.py",
            id="script",
        ),
        pytest.param(
            None,
            "project-index.yaml",
            "scripts/generate.py",
            "../drafts/skip.yaml",
            "drafts",
            "drafts/skip.yaml",
            id="excluded",
        ),
        pytest.param(
            None,
            "project-index.yaml",
            "scripts/generate.py",
            "../schemas/rule.schema.yaml",
            "documents[notes].schema",
            "schemas/rule.schema.yaml",
            id="schema",
        ),
        pytest.param(
            "sub",
            "sub/project-index.yaml",
            "sub/scripts/generate.py",
            "../sub/project-index.yaml",
            "配信元の設定",
            "sub/project-index.yaml",
            id="config_under_paths_base",
        ),
        pytest.param(
            "sub",
            "sub/project-index.yaml",
            "sub/scripts/generate.py",
            "../sub/scripts/generate.py",
            "generators[generate]",
            "sub/scripts/generate.py",
            id="script_under_paths_base",
        ),
    ],
)
def test_write_docs_when_non_document_file_not_adoptable(
    make_env: Callable[..., WriteEnv],
    config_dir: str | None,
    config_file: str,
    script_file: str,
    path: str,
    expected_rule: str,
    expected_file: str,
) -> None:
    """配信元の文書でないファイルを本文のファイルにできない（異常系）。"""
    # 準備
    files = {
        **_notes_files(),
        config_file: "name: sample\n",
        script_file: GENERATE_SCRIPT,
        "drafts/skip.yaml": SKIPPED_DRAFT,
    }
    env = make_env(
        files,
        tables=[_notes_table(), _rules_table(), _drafts_table()],
        generators=[ScriptEntry(id="generate", run=["python3", "scripts/generate.py"])],
        config_dir=config_dir,
    )
    before = (env.worktree / expected_file).read_text(encoding="utf-8")
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(
            operations=[CreateOp(op="create", kind="notes", data={"id": "n20", "path": path})]
        )
    violations = exc_info.value.violations
    assert [(v.index, v.path) for v in violations] == [(0, "operations[0].path")]
    assert expected_rule in violations[0].rule
    assert "どれでもないパス" in violations[0].fix
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == NOTES
    assert (env.worktree / expected_file).read_text(encoding="utf-8") == before


NESTED_NOTES = "items:\n  - id: n1\n    meta:\n      path: n1.md\n  - id: n3\n"


NESTED_N1_VERSION = value_hash([{"id": "n1", "meta": {"path": "n1.md"}}, NOTE_1])


def _nested_table() -> DocumentTable:
    """`body_file` が入れ子の列（`meta.path`）の `records` の行を返す。"""
    return DocumentTable(
        id="notes",
        paths=["notes/index.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="meta.path",
    )


def _nested_files() -> dict[str, str]:
    """入れ子の列で本文のファイルを持つ n1 と、持たない n3 を持つ配信元のファイルを返す。"""
    return {
        "notes/index.yaml": NESTED_NOTES,
        "notes/n1.md": NOTE_1,
        "schemas/rule.schema.yaml": SCHEMA,
    }


def test_write_docs_when_nested_body_file(make_env: Callable[..., WriteEnv]) -> None:
    """入れ子の `body_file` の列の置き換え・更新・本文の付与（正常系）。"""
    # 準備
    env = make_env(_nested_files(), tables=[_nested_table()])
    # 実行
    replaced = env.write(
        operations=[
            ReplaceOp(
                op="replace",
                id="n1",
                expected_version=NESTED_N1_VERSION,
                data={"id": "n1", "meta": {"path": "n1.md"}, "title": "t"},
            )
        ]
    )
    updated = env.write(
        operations=[
            UpdateOp(
                op="update",
                id="n1",
                expected_version=replaced.results[0].version,
                set={"meta.path": "n1.md", "title": "u"},
            )
        ]
    )
    bodied = env.write(
        operations=[
            UpdateOp(
                op="update",
                id="n3",
                expected_version=value_hash({"id": "n3"}),
                set={"meta.path": "n3.md", "@body": "本文\n"},
            )
        ]
    )
    # 検証
    index = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert replaced.results[0].status == "replaced"
    assert updated.results[0].status == "updated"
    assert "title: u" in index
    assert bodied.results[0].status == "updated"
    assert (env.worktree / "notes/n3.md").read_text(encoding="utf-8") == "本文\n"
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == NOTE_1


@pytest.mark.parametrize(
    ("operation", "expected_path"),
    [
        pytest.param(
            ReplaceOp(op="replace", id="n1", expected_version=NESTED_N1_VERSION, data={"id": "n1"}),
            "operations[0].data.meta.path",
            id="replace_without_column",
        ),
        pytest.param(
            UpdateOp(op="update", id="n1", expected_version=NESTED_N1_VERSION, unset=["meta.path"]),
            "operations[0].unset.meta.path",
            id="unset_column",
        ),
        pytest.param(
            UpdateOp(
                op="update", id="n3", expected_version=value_hash({"id": "n3"}), set={"@body": "x"}
            ),
            "operations[0].set.meta.path",
            id="update_body_only",
        ),
    ],
)
def test_write_docs_when_nested_body_file_rejected(
    make_env: Callable[..., WriteEnv], operation: Operation, expected_path: str
) -> None:
    """入れ子の `body_file` の列を除く・片方だけを渡す操作（異常系）。"""
    # 準備
    env = make_env(_nested_files(), tables=[_nested_table()])
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        env.write(operations=[operation])
    assert [v.path for v in exc_info.value.violations] == [expected_path]
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == NESTED_NOTES


def _with_related() -> dict[str, str]:
    """文書 1 の `related` が文書 2 を指す配信元のファイルを返す。"""
    return {
        "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\nrelated:\n  - to: doc-2\n    type: references\n",
        "docs/rule/doc-2.yaml": DOC_2,
        "schemas/rule.schema.yaml": SCHEMA,
    }


def test_delete_docs(make_env: Callable[..., WriteEnv]) -> None:
    """ワークツリーから消す（正常系）。"""
    # 準備
    env = make_env()
    targets = [DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2))]
    # 実行
    result = env.delete(targets=targets)
    # 検証
    assert result.results[0].status == "deleted"
    assert not (env.worktree / "docs/rule/doc-2.yaml").exists()
    assert (env.clone / "docs/rule/doc-2.yaml").exists()


def test_delete_docs_when_unlink(make_env: Callable[..., WriteEnv]) -> None:
    """参照も外す（正常系）。"""
    # 準備
    env = make_env(_with_related())
    targets = [DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2))]
    # 実行
    result = env.delete(targets=targets, on_referenced="unlink")
    # 検証
    text = (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert not (env.worktree / "docs/rule/doc-2.yaml").exists()
    assert "doc-2" not in text
    assert result.unlinked == [("doc-1", content_hash(text))]


def test_delete_docs_when_unlink_indent_preserved(make_env: Callable[..., WriteEnv]) -> None:
    """参照を外した文書の配列の字下げを保つ（正常系）。"""
    # 準備
    doc_1 = "id: doc-1\nname: 文書 1\n"
    doc_2 = (
        "id: doc-2\nname: 文書 2\nrelated:\n- to: doc-1\n  type: references\n"
        "- to: doc-3\n  type: references\n"
    )
    env = make_env(
        {
            "docs/rule/doc-1.yaml": doc_1,
            "docs/rule/doc-2.yaml": doc_2,
            "docs/rule/doc-3.yaml": "id: doc-3\nname: 文書 3\n",
            "schemas/rule.schema.yaml": SCHEMA,
        }
    )
    targets = [DeleteTarget(id="doc-1", expected_version=content_hash(doc_1))]
    # 実行
    env.delete(targets=targets, on_referenced="unlink")
    # 検証
    text = (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8")
    assert text == "id: doc-2\nname: 文書 2\nrelated:\n- to: doc-3\n  type: references\n"


def test_delete_docs_when_unlink_nested(make_env: Callable[..., WriteEnv]) -> None:
    """入れ子の参照も外す（正常系）。"""
    # 準備
    n1 = (
        "id: n1\nname: n1\nrefs:\n  - to: n2\n    type: references\n"
        "  - to: n3\n    type: references\nfunctions:\n  - name: f\n"
        "    refs:\n      - to: n2\n        type: references\n"
    )
    n2 = "id: n2\nname: n2\n"
    files = {
        "nested/n1.yaml": n1,
        "nested/n2.yaml": n2,
        "nested/n3.yaml": "id: n3\nname: n3\n",
        "schemas/rule.schema.yaml": SCHEMA,
    }
    table = DocumentTable(
        id="rules",
        paths=["nested/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"related": "**.refs[]"},
    )
    env = make_env(files, tables=[table])
    targets = [DeleteTarget(id="n2", expected_version=content_hash(n2))]
    # 実行
    result = env.delete(targets=targets, on_referenced="unlink")
    # 検証
    text = (env.worktree / "nested/n1.yaml").read_text(encoding="utf-8")
    data = load_yaml(text)
    assert not (env.worktree / "nested/n2.yaml").exists()
    assert data["refs"] == [{"to": "n3", "type": "references"}]
    assert dig(data, "functions", 0, "refs") == []
    assert result.unlinked == [("n1", content_hash(text))]


def test_delete_docs_when_records_indent_preserved(make_env: Callable[..., WriteEnv]) -> None:
    """`records` の要素の削除で管理用の YAML の配列の字下げを保つ（正常系）。"""
    # 準備
    files = {
        "data/list.yaml": "items:\n- id: a\n  path: a.txt\n- id: b\n  path: b.txt\n",
        "data/a.txt": "a\n",
        "data/b.txt": "b\n",
    }
    table = DocumentTable(
        id="items",
        paths=["data/list.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="path",
    )
    env = make_env(files, tables=[table])
    targets = [
        DeleteTarget(id="b", expected_version=value_hash([{"id": "b", "path": "b.txt"}, "b\n"]))
    ]
    # 実行
    env.delete(targets=targets)
    # 検証
    text = (env.worktree / "data/list.yaml").read_text(encoding="utf-8")
    assert text == "items:\n- id: a\n  path: a.txt\n"


def test_delete_docs_when_records(
    make_env: Callable[..., WriteEnv],
) -> None:
    """配列の要素を消す（正常系）。"""
    # 準備
    files = {
        "data/list.yaml": "items:\n  - id: a\n    path: a.txt\n  - id: b\n    path: b.txt\n",
        "data/a.txt": "a\n",
        "data/b.txt": "b\n",
    }
    table = DocumentTable(
        id="items",
        paths=["data/list.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
        body_file="path",
    )
    env = make_env(files, tables=[table])
    targets = [
        DeleteTarget(id="b", expected_version=value_hash([{"id": "b", "path": "b.txt"}, "b\n"]))
    ]
    # 実行
    env.delete(targets=targets)
    # 検証
    text = (env.worktree / "data/list.yaml").read_text(encoding="utf-8")
    assert "id: a" in text
    assert "id: b" not in text
    assert not (env.worktree / "data/b.txt").exists()
    assert (env.worktree / "data/a.txt").read_text(encoding="utf-8") == "a\n"


def test_delete_docs_when_body_file_shared(
    make_env: Callable[..., WriteEnv],
) -> None:
    """ほかの要素も指す本文のファイルを残す（正常系）。"""
    # 準備
    files = {
        "notes/index.yaml": "items:\n  - id: n1\n    path: n1.md\n  - id: n3\n    path: n1.md\n",
        "notes/n1.md": "# n1\n",
    }
    env = make_env(files, tables=[_notes_table()])
    targets = [
        DeleteTarget(
            id="n3", expected_version=value_hash([{"id": "n3", "path": "n1.md"}, "# n1\n"])
        )
    ]
    # 実行
    env.delete(targets=targets)
    # 検証
    text = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert "id: n1" in text
    assert "id: n3" not in text
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == "# n1\n"


def test_delete_docs_when_body_file_absent(make_env: Callable[..., WriteEnv]) -> None:
    """本文のファイルを持たない要素を削除する（正常系）。"""
    # 準備
    files = {
        "notes/index.yaml": "items:\n  - id: n1\n    path: n1.md\n  - id: n4\n",
        "notes/n1.md": "# n1\n",
    }
    env = make_env(files, tables=[_notes_table()])
    targets = [DeleteTarget(id="n4", expected_version=value_hash({"id": "n4"}))]
    # 実行
    env.delete(targets=targets)
    # 検証
    text = (env.worktree / "notes/index.yaml").read_text(encoding="utf-8")
    assert text == "items:\n  - id: n1\n    path: n1.md\n"
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == "# n1\n"


def test_delete_docs_when_referenced(make_env: Callable[..., WriteEnv]) -> None:
    """参照されている（異常系）。"""
    # 準備
    files = _with_related()
    env = make_env(files)
    targets = [DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2))]
    # 実行・検証
    with pytest.raises(DocumentReferencedError) as exc_info:
        env.delete(targets=targets)
    assert exc_info.value.referrers == ["doc-1"]
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == files[
        "docs/rule/doc-1.yaml"
    ]


def test_delete_docs_when_not_allowed(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., SourceRegistry],
) -> None:
    """削除を許していない（異常系）。"""
    # 準備
    root = tmp_path / "memo"
    write_files(root, {"docs/doc-1.yaml": DOC_1})
    table = DocumentTable(
        id="rules", paths=["docs/*.yaml"], schema_path="schemas/rule.schema.yaml", writable=False
    )
    source = make_served_source(
        id="memo", root=root, config=make_source_config(documents=[table]), scope_write=[str(root)]
    )
    store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
    request = DeleteRequest(
        cwd=str(root), targets=[DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1))]
    )
    # 実行・検証
    with pytest.raises(DeleteNotAllowedError) as exc_info:
        delete_docs(
            request,
            registry=make_registry(source),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            locks=SourceLocks(),
            repo_locks=RepositoryLocks(),
            timeout_sec=10,
        )
    assert exc_info.value.kind == "rules"


def test_write_docs_when_tags_are_objects(make_env: Callable[..., WriteEnv]) -> None:
    """オブジェクトの配列のタグへ書き戻す（正常系）。"""
    # 準備
    rule = "id: r1\nname: 規約 1\ntags:\n  - name: a\n    main: true\n  - name: b\n"
    files = {"docs/rule/r1.yaml": rule, "schemas/rule.schema.yaml": SCHEMA}
    table = DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        metadata={"tags": "tags[].name", "main_tags": "tags[main].name"},
    )
    env = make_env(files, tables=[table])
    path = env.worktree / "docs/rule/r1.yaml"
    # 実行
    env.write(
        operations=[
            UpdateOp(
                op="update", id="r1", expected_version=content_hash(rule), add_to={"tags": ["c"]}
            )
        ]
    )
    added = path.read_text(encoding="utf-8")
    env.write(
        operations=[
            UpdateOp(
                op="update",
                id="r1",
                expected_version=content_hash(added),
                set={"main_tags": ["c"]},
            )
        ]
    )
    # 検証
    assert load_yaml(added)["tags"] == [
        {"name": "a", "main": True},
        {"name": "b"},
        {"name": "c"},
    ]
    assert load_yaml(path.read_text(encoding="utf-8"))["tags"] == [
        {"name": "a"},
        {"name": "b"},
        {"name": "c", "main": True},
    ]


def _limits(write_remaining: float, respond_remaining: float = 48) -> CallLimits:
    """残りの時間を決めた呼び出しの期限を作る（時計は 0 のまま進まない）。"""
    return CallLimits(
        write_deadline=Deadline(
            limit_sec=write_remaining,
            key="timeouts.docs_mcp_write_deadline_sec",
            started=0,
            clock=lambda: 0,
        ),
        respond_by=Deadline(
            limit_sec=respond_remaining,
            key="timeouts.docs_mcp_response_sec",
            started=0,
            clock=lambda: 0,
        ),
    )


def test_write_docs_when_deadline_passed(make_env: Callable[..., WriteEnv]) -> None:
    """置き換える前に期限を過ぎている（異常系）。"""
    # 準備
    env = make_env()
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "新しい名前"}
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        env.write(operations=[operation], session_id="s1", limits=_limits(0))
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert env.seen.activity(SessionKey.of("s1", None), "sample") == []


def test_write_docs_when_deadline_passed_not_atomic(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`atomic: false` でも期限の超過は全体を止める（異常系）。"""
    # 準備
    env = make_env()

    def _passed(*_args: object, **_kwargs: object) -> list[list[Violation]]:
        raise WriteDeadlineExceededError(
            message="書き込みの期限（32 秒）を超えたため、ファイルを書き換えずに止めました（経過 33.0 秒）",
            deadline_sec=32,
            elapsed_sec=33.0,
        )

    monkeypatch.setattr(check_state_module, "check_scripts", _passed)
    operations = [
        UpdateOp(op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "一"}),
        UpdateOp(op="update", id="doc-2", expected_version=content_hash(DOC_2), set={"name": "二"}),
    ]
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        env.write(operations=operations, atomic=False, limits=_limits(30))
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2


def test_write_docs_when_no_time_for_generators(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """応答の上限まで時間が無ければ生成を動かさない（正常系）。"""
    # 準備
    calls: list[object] = []

    def counting(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(run)
        raise AssertionError

    monkeypatch.setattr(dispatch_module, "run_script_at", counting)
    generators = [ScriptEntry(id="index", run=[sys.executable, "-c", "pass"])]
    table = DocumentTable(
        id="rules",
        paths=["docs/rule/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        after_write=["index"],
    )
    env = make_env(tables=[table], generators=generators, ids_format="{kind}-{slug}")
    operation = CreateOp(op="create", kind="rules", data={"name": "Doc Three"})
    # 実行
    result = env.write(operations=[operation], limits=_limits(30, 0))
    # 検証
    assert result.applied is True
    assert (env.worktree / "docs/rule/rules-doc-three.yaml").exists()
    assert calls == []


def test_delete_docs_when_deadline_passed(make_env: Callable[..., WriteEnv]) -> None:
    """消す前に期限を過ぎている（異常系）。"""
    # 準備
    env = make_env()
    targets = [DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2))]
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        env.delete(targets=targets, limits=_limits(0))
    assert (env.worktree / "docs/rule/doc-2.yaml").exists()


def test_write_docs_when_rename(make_env: Callable[..., WriteEnv]) -> None:
    """改名と参照元の追随（正常系）。"""
    # 準備
    env = make_env(_with_related())
    operation = RenameOp(
        op="rename", id="doc-2", expected_version=content_hash(DOC_2), new_id="doc-9"
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    renamed = result.results[0]
    referrer = result.results[1]
    assert renamed.status == "renamed"
    assert renamed.id == "doc-9"
    assert renamed.path == "docs/rule/doc-9.yaml"
    assert renamed.renamed_from == "doc-2"
    assert referrer.index == 0
    assert referrer.id == "doc-1"
    assert referrer.status == "updated"
    assert len(referrer.references) == 1
    assert not (env.worktree / "docs/rule/doc-2.yaml").exists()
    assert (env.worktree / "docs/rule/doc-9.yaml").read_text(encoding="utf-8") == (
        "id: doc-9\nname: 文書 2\n"
    )
    assert "to: doc-9" in (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")


def _items_table() -> DocumentTable:
    """`body_file` を持たない `records` の行を返す。"""
    return DocumentTable(
        id="items",
        paths=["items/index.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
    )


def _items(referring: int) -> str:
    """3 要素のうち先頭の `referring` 要素の `related` が文書 2 を指す管理用の YAML を返す。"""
    lines = ["items:"]
    for number in range(1, 4):
        lines += [f"  - id: i{number}", f"    name: 要素 {number}"]
        if number <= referring:
            lines += ["    related:", "      - to: doc-2", "        type: references"]
    return "\n".join(lines) + "\n"


def _count_roundtrip_loads(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """往復編集の読み込みを、読み込んだパスを記録して本物を呼ぶものに差し替える。"""
    loaded: list[str | None] = []
    real = session_module.load_roundtrip

    def counting(text: str, *args: object, **kwargs: object) -> CommentedMap:
        loaded.append(cast("str | None", kwargs.get("file")))
        return real(text, *args, **kwargs)

    # 文書の内容は session.py、参照元の管理用の YAML は rename_referrers.py で読み込む
    monkeypatch.setattr(session_module, "load_roundtrip", counting)
    monkeypatch.setattr(rename_referrers_module, "load_roundtrip", counting)
    return loaded


def test_write_docs_when_rename_reads_candidates_only(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """改名で参照元の候補のファイルだけを 1 回ずつ読み込む（正常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-1.yaml": DOC_1,
            "docs/rule/doc-2.yaml": DOC_2,
            "items/index.yaml": _items(1),
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_rules_table(), _items_table()],
    )
    loaded = _count_roundtrip_loads(monkeypatch)
    operation = RenameOp(
        op="rename", id="doc-2", expected_version=content_hash(DOC_2), new_id="doc-9"
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert loaded.count("docs/rule/doc-1.yaml") == 0
    assert loaded.count("items/index.yaml") == 1
    referrers = [item for item in result.results if item.status == "updated"]
    assert [item.id for item in referrers] == ["i1"]
    assert len(referrers[0].references) == 1
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert "to: doc-9" in (env.worktree / "items/index.yaml").read_text(encoding="utf-8")


def test_write_docs_when_rename_records_referrers(
    make_env: Callable[..., WriteEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧 ID を指す要素が複数ある管理用の YAML も 1 回だけ読み込む（正常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-2.yaml": DOC_2,
            "items/index.yaml": _items(2),
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_rules_table(), _items_table()],
    )
    loaded = _count_roundtrip_loads(monkeypatch)
    operation = RenameOp(
        op="rename", id="doc-2", expected_version=content_hash(DOC_2), new_id="doc-9"
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert loaded.count("items/index.yaml") == 1
    referrers = [item for item in result.results if item.status == "updated"]
    assert sorted(item.id or "" for item in referrers) == ["i1", "i2"]
    assert all(len(item.references) == 1 for item in referrers)
    text = (env.worktree / "items/index.yaml").read_text(encoding="utf-8")
    assert text.count("to: doc-9") == 2
    assert "doc-2" not in text


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        pytest.param({}, InvalidArgumentError, id="no_new_id_and_path"),
        pytest.param({"new_id": "doc-1"}, ValidationFailedError, id="id_exists"),
    ],
)
def test_write_docs_when_rename_invalid(
    make_env: Callable[..., WriteEnv], changes: YamlObject, error: type[Exception]
) -> None:
    """改名の引数の誤り（異常系）。"""
    # 準備
    env = make_env()
    operation = RenameOp.model_validate(
        {"op": "rename", "id": "doc-2", "expected_version": content_hash(DOC_2), **changes}
    )
    # 実行・検証
    with pytest.raises(error):
        env.write(operations=[operation])
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8") == DOC_2


ANYWHERE_DOC = "id: a1\nname: 文書 a1\n"


def _parent_outside(_outside: Path) -> str:
    """配信元の直下より上のフォルダを `..` で指すパス。"""
    return "../outside/a1.yaml"


def _absolute_outside(outside: Path) -> str:
    """配信元の外の一時フォルダの下を指す絶対パス。"""
    return str(outside / "a1.yaml")


@pytest.mark.parametrize(
    "outside_path",
    [
        pytest.param(_parent_outside, id="parent"),
        pytest.param(_absolute_outside, id="absolute"),
    ],
)
def test_write_docs_when_rename_new_path_outside_source(
    make_env: Callable[..., WriteEnv],
    tmp_path_factory: pytest.TempPathFactory,
    outside_path: Callable[[Path], str],
) -> None:
    """1 ファイル 1 文書の改名先のパスが配信元の外を指す（異常系）。"""
    # 準備
    table = DocumentTable(
        id="anywhere",
        paths=["**/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        exclude=["schemas/rule.schema.yaml"],
    )
    env = make_env(
        {"anywhere/a1.yaml": ANYWHERE_DOC, "schemas/rule.schema.yaml": SCHEMA}, tables=[table]
    )
    outside = tmp_path_factory.mktemp("outside")
    new_path = outside_path(outside)
    operation = RenameOp(
        op="rename", id="a1", expected_version=content_hash(ANYWHERE_DOC), new_path=new_path
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="配信元の外を指します") as exc_info:
        env.write(operations=[operation])
    assert exc_info.value.violations[0].path == "operations[0].new_path"
    assert "配信元の外を指します" in exc_info.value.violations[0].rule
    assert (env.worktree / "anywhere/a1.yaml").read_text(encoding="utf-8") == ANYWHERE_DOC
    assert not (env.worktree.parent / "outside/a1.yaml").exists()
    assert not (outside / "a1.yaml").exists()


def _with_words() -> dict[str, str]:
    """タグ `topic:a` の文書 2 件と持たない文書 1 件が `旧語` を持つ配信元のファイルを返す。"""
    return {
        "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\ntags: [topic:a]\nbody: 旧語と旧語\n",
        "docs/rule/doc-2.yaml": "id: doc-2\nname: 旧語\ntags: [topic:a]\n",
        "docs/rule/doc-3.yaml": "id: doc-3\nname: 旧語\n",
        "schemas/rule.schema.yaml": SCHEMA,
    }


def test_write_docs_when_replace_text(make_env: Callable[..., WriteEnv]) -> None:
    """一括置換（正常系）。"""
    # 準備
    env = make_env(_with_words())
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="tags", op="eq", values=["topic:a"]),
        old="旧語",
        new="新語",
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert [(item.index, item.id, item.status, item.count) for item in result.results] == [
        (0, "doc-1", "updated", 2),
        (0, "doc-2", "updated", 1),
    ]
    assert "body: 新語と新語" in (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert (env.worktree / "docs/rule/doc-3.yaml").read_text(encoding="utf-8") == (
        "id: doc-3\nname: 旧語\n"
    )


def test_write_docs_when_replace_text_invalid(make_env: Callable[..., WriteEnv]) -> None:
    """置換した文書が検査に合格しない（異常系）。"""
    # 準備
    # 2 件目の文書だけが置換した `name` に改行を持ち、スキーマに合格しない
    one_line = SCHEMA + "properties:\n  name:\n    type: string\n    pattern: '^[^\\n]+$'\n"
    env = make_env({**_with_words(), "schemas/rule.schema.yaml": one_line})
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="tags", op="eq", values=["topic:a"]),
        old="旧語",
        new="新\n語",
    )
    # 実行
    result = env.write(operations=[operation], atomic=False)
    # 検証
    assert len(result.results) == 1
    assert result.results[0].status == "failed"
    assert "doc-2" in str(result.results[0].errors)
    assert "旧語" in (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert "旧語" in (env.worktree / "docs/rule/doc-2.yaml").read_text(encoding="utf-8")


def test_write_docs_when_rename_body_references(make_env: Callable[..., WriteEnv]) -> None:
    """改名で本文のファイルの中のリンクも追随する（正常系）。"""
    # 準備
    files = {
        "notes/index.yaml": "items:\n  - id: n1\n    path: n1.md\n  - id: n2\n    path: n2.py\n",
        "notes/n1.md": "[文書 2](id:doc-2)\n[文書 2](../docs/rule/doc-2.yaml)\n",
        "notes/n2.py": "# id:doc-2\n",
        "docs/rule/doc-1.yaml": DOC_1,
        "docs/rule/doc-2.yaml": DOC_2,
        "schemas/rule.schema.yaml": SCHEMA,
    }
    env = make_env(files, tables=[_notes_table(), _rules_table()])
    operation = RenameOp(
        op="rename", id="doc-2", expected_version=content_hash(DOC_2), new_id="doc-9"
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    n1 = [item for item in result.results if item.id == "n1"]
    assert [item.id for item in result.results if item.id == "n2"] == []
    assert n1[0].status == "updated"
    assert n1[0].references == [
        ReferenceChange(path="@body", before="id:doc-2", after="id:doc-9"),
        ReferenceChange(
            path="@body", before="../docs/rule/doc-2.yaml", after="../docs/rule/doc-9.yaml"
        ),
    ]
    assert "@@ notes/n1.md" in (n1[0].diff or "")
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == (
        "[文書 2](id:doc-9)\n[文書 2](../docs/rule/doc-9.yaml)\n"
    )
    assert (env.worktree / "notes/n2.py").read_text(encoding="utf-8") == "# id:doc-2\n"
    assert (env.worktree / "notes/index.yaml").read_text(encoding="utf-8") == files[
        "notes/index.yaml"
    ]


def _body_words() -> dict[str, str]:
    """タグ `topic:a` の要素の本文のファイルが `旧語` を持つ配信元のファイルを返す。"""
    return {
        "notes/index.yaml": (
            "items:\n"
            "  - id: n1\n    name: n1\n    path: n1.md\n    tags: [topic:a]\n"
            "  - id: n3\n    name: n3\n    path: n3.py\n    tags: [topic:a]\n"
            "  - id: n4\n    name: n4\n    path: n1.md\n    tags: [topic:a]\n"
        ),
        "notes/n1.md": "# 旧語\n旧語と別の語\n",
        "notes/n3.py": "# 旧語\n",
        "docs/rule/doc-1.yaml": DOC_1,
        "schemas/rule.schema.yaml": SCHEMA,
    }


@pytest.mark.parametrize(
    ("fields", "expected", "body"),
    [
        pytest.param(None, [(0, "n1", "updated", 2)], "# 新語\n新語と別の語\n", id="all"),
        pytest.param(["name"], [], "# 旧語\n旧語と別の語\n", id="name_only"),
        pytest.param(
            ["@body"], [(0, "n1", "updated", 2)], "# 新語\n新語と別の語\n", id="body_only"
        ),
    ],
)
def test_write_docs_when_replace_text_body(
    make_env: Callable[..., WriteEnv],
    fields: list[str] | None,
    expected: list[tuple[int, str, str, int]],
    body: str,
) -> None:
    """一括置換で本文のファイルも置換する（正常系）。"""
    # 準備
    env = make_env(_body_words(), tables=[_notes_table(), _rules_table()])
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="tags", op="eq", values=["topic:a"]),
        old="旧語",
        new="新語",
        fields=fields,
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert [(item.index, item.id, item.status, item.count) for item in result.results] == expected
    assert (env.worktree / "notes/n1.md").read_text(encoding="utf-8") == body
    assert (env.worktree / "notes/n3.py").read_text(encoding="utf-8") == "# 旧語\n"


GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4" * 4 + "E5f6"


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


def test_write_docs_when_direct_commit_checks(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """直コミットの確認で断る（異常系）。"""
    # 準備
    commit_env = make_commit_env()
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    commit = CommitSpec(message="docs: 追加する")
    not_allowed = CreateOp(op="create", kind="notes", data={"id": "note-2", "name": "メモ 2"})
    secret = CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": f"鍵 {GITHUB_TOKEN}"})
    not_committable = CreateOp(op="create", kind="terms", data={"id": "term-2", "name": "用語 2"})
    # 実行・検証
    with pytest.raises(ValidationFailedError) as not_allowed_info:
        commit_env.env.write(operations=[not_allowed], source="sample", commit=commit)
    with pytest.raises(ValidationFailedError) as secret_info:
        commit_env.env.write(operations=[secret], source="sample", commit=commit)
    with pytest.raises(DirectCommitNotPermittedError, match="terms"):
        commit_env.env.write(operations=[not_committable], source="sample", commit=commit)
    assert [item.index for item in not_allowed_info.value.violations] == [0]
    assert [item.index for item in secret_info.value.violations] == [0]
    assert GITHUB_TOKEN not in repr(secret_info.value)
    assert run_git(commit_env.develop, "status", "--porcelain").strip() == ""
    assert run_git(commit_env.develop, "rev-parse", "HEAD").strip() == remote_head
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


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


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(
            UpdateOp(op="update", id="f1", expected_version=F1_VERSION, set={"@body": "x\n"}),
            id="set_body",
        ),
        pytest.param(
            UpdateOp(
                op="update",
                id="f1",
                expected_version=F1_VERSION,
                text_edits=[TextEdit(field="@body", old="文書 1", new="文書 X")],
            ),
            id="text_edits_body",
        ),
        pytest.param(
            RenameOp(
                op="rename", id="f1", expected_version=F1_VERSION, new_path="docs/files/f2.md"
            ),
            id="rename_new_path",
        ),
        pytest.param(
            RenameOp(op="rename", id="doc-1", expected_version=content_hash(DOC_1), new_id="doc-8"),
            id="rename_referrer",
        ),
        pytest.param(
            ReplaceTextOp(
                op="replace_text",
                filter=Condition(field="id", op="eq", values=["f1"]),
                old="文書 1",
                new="文書 X",
            ),
            id="replace_text",
        ),
    ],
)
def test_write_docs_when_direct_commit_body_not_allowed(
    make_commit_env: Callable[..., CommitEnv],
    run_git: Callable[..., str],
    operation: Operation,
) -> None:
    """本文の直コミットを断る種類の本文が変わる操作を断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(files_kind=True)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        commit_env.env.write(
            operations=[operation], source="sample", commit=CommitSpec(message="docs: 更新する")
        )
    assert [(item.index, item.doc) for item in info.value.violations] == [(0, "f1")]
    assert (commit_env.develop / "docs/files/f1.md").read_text(encoding="utf-8") == F1_BODY
    assert (commit_env.develop / "docs/files/index.yaml").read_text(encoding="utf-8") == FILES_INDEX
    assert run_git(commit_env.develop, "status", "--porcelain").strip() == ""
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_write_docs_when_direct_commit_metadata_only(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """本文の直コミットを断る種類のメタデータだけを直コミットする（正常系）。"""
    # 準備
    commit_env = make_commit_env(files_kind=True)
    operation = UpdateOp(
        op="update",
        id="f1",
        expected_version=F1_VERSION,
        set={"name": "変えた案内", "tags": ["topic:a"]},
    )
    # 実行
    result = commit_env.env.write(
        operations=[operation], source="sample", commit=CommitSpec(message="docs: 更新する")
    )
    # 検証
    assert result.applied is True
    assert [item.status for item in result.results] == ["updated"]
    changed = run_git(commit_env.bare, "diff", "--name-only", "data~1", "data").split()
    assert changed == ["docs/files/index.yaml"]
    assert (commit_env.develop / "docs/files/f1.md").read_text(encoding="utf-8") == F1_BODY


def test_delete_docs_when_direct_commit_body_not_allowed(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """本文の直コミットを断る種類の本文のファイルを削除する操作を断る（異常系）。"""
    # 準備
    commit_env = make_commit_env(files_kind=True)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    # 実行・検証
    with pytest.raises(ValidationFailedError) as info:
        commit_env.env.delete(
            targets=[DeleteTarget(id="f1", expected_version=F1_VERSION)],
            source="sample",
            commit=CommitSpec(message="docs: 削除する"),
        )
    assert [(item.index, item.doc) for item in info.value.violations] == [(0, "f1")]
    assert (commit_env.develop / "docs/files/f1.md").read_text(encoding="utf-8") == F1_BODY
    assert (commit_env.develop / "docs/files/index.yaml").read_text(encoding="utf-8") == FILES_INDEX
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def test_write_docs_when_direct_commit_generator_failed(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """生成の失敗（異常系）。"""
    # 準備
    generators = [ScriptEntry(id="index", run=[sys.executable, "-c", "raise SystemExit(1)"])]
    commit_env = make_commit_env(generators=generators)
    remote_head = run_git(commit_env.bare, "rev-parse", "data").strip()
    operation = CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})
    # 実行・検証
    with pytest.raises(DirectCommitGeneratorError):
        commit_env.env.write(
            operations=[operation], source="sample", commit=CommitSpec(message="docs: 追加する")
        )
    assert not (commit_env.develop / "docs/rule/doc-9.yaml").exists()
    assert run_git(commit_env.develop, "rev-parse", "HEAD").strip() == remote_head
    assert run_git(commit_env.bare, "rev-parse", "data").strip() == remote_head


def _not_atomic(_env: CommitEnv) -> dict[str, object]:
    """atomic: false の引数。"""
    return {"atomic": False}


def _with_worktree(env: CommitEnv) -> dict[str, object]:
    """コミットするブランチのワークツリーを指す worktree の引数。"""
    return {"worktree": str(env.develop)}


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(_not_atomic, id="not-atomic"),
        pytest.param(_with_worktree, id="worktree"),
    ],
)
def test_write_docs_when_direct_commit_invalid_arguments(
    extra: Callable[[CommitEnv], dict[str, object]], make_commit_env: Callable[..., CommitEnv]
) -> None:
    """引数の組み合わせ（異常系）。"""
    # 準備
    commit_env = make_commit_env()
    operation = CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="commit"):
        # 引数の組み合わせはパラメーターごとに変わる
        cast("Callable[..., WriteResult]", commit_env.env.write)(
            operations=[operation],
            source="sample",
            commit=CommitSpec(message="docs: 追加する"),
            **extra(commit_env),
        )


def test_write_docs_when_direct_commit_not_permitted_workplace(
    tmp_path: Path, make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """直コミットを呼べない作業場所は取得の前に断る（異常系）。"""
    # 準備
    commit_env = make_commit_env()
    other = tmp_path / "other"
    run_git(tmp_path, "clone", "-b", "data", str(commit_env.bare), str(other))
    (other / "ahead.txt").write_text("ahead\n", encoding="utf-8")
    run_git(other, "add", "-A")
    run_git(other, "commit", "-m", "ahead")
    run_git(other, "push", "origin", "data")
    tracking = run_git(commit_env.develop, "rev-parse", "origin/data").strip()
    head = run_git(commit_env.develop, "rev-parse", "HEAD").strip()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    commit_env.env.worktree = elsewhere
    operation = CreateOp(op="create", kind="rules", data={"id": "doc-9", "name": "文書 9"})
    # 実行・検証
    with pytest.raises(DirectCommitNotPermittedError, match="直コミットはできません"):
        commit_env.env.write(
            operations=[operation], source="sample", commit=CommitSpec(message="docs: 追加する")
        )
    assert run_git(commit_env.develop, "rev-parse", "origin/data").strip() == tracking
    assert run_git(commit_env.develop, "rev-parse", "HEAD").strip() == head


def test_write_docs_when_commit_branch_worktree(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """コミットするブランチのワークツリーへの書き込みはリポジトリの排他を待つ（異常系）。"""
    # 準備
    commit_env = make_commit_env()
    env = commit_env.env
    env.worktree = commit_env.develop
    repo = Path(
        run_git(
            commit_env.develop, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ).strip()
    )
    started = time.monotonic()
    limits = CallLimits(
        write_deadline=Deadline(
            limit_sec=0.2, key="timeouts.docs_mcp_write_deadline_sec", started=started
        ),
        respond_by=Deadline(limit_sec=48, key="timeouts.docs_mcp_response_sec", started=started),
    )
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "待つ"}
    )
    # 実行・検証
    with env.repo_locks.hold(repo, limits.respond_by), pytest.raises(WriteDeadlineExceededError):
        env.write(operations=[operation], limits=limits)
    assert (commit_env.develop / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1


def test_write_docs_when_other_worktree(
    make_commit_env: Callable[..., CommitEnv], run_git: Callable[..., str]
) -> None:
    """別のワークツリーへの書き込みは待たない（正常系）。"""
    # 準備
    commit_env = make_commit_env()
    env = commit_env.env
    other = env.clone / ".claude" / "worktrees" / "x"
    env.worktree = other
    repo = Path(run_git(other, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(DOC_1), set={"name": "待たない"}
    )
    # 実行
    with env.repo_locks.hold(repo, _limits(32).write_deadline):
        result = env.write(operations=[operation])
    # 検証
    assert result.applied is True
    assert "待たない" in (other / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")


DELETE_GUARD = (
    "import json, os, sys\n"
    "doc = {'id': sys.stdin.read().splitlines()[0].removeprefix('id: ')}\n"
    "ids = os.environ.get('PROJECT_INDEX_DELETE_IDS', '').split()\n"
    "always, needs, needed = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "bad = doc['id'] == always or (doc['id'] == needs and needed not in ids)\n"
    "print(json.dumps([{'path': '$', 'rule': 'guard'}] if bad else []))\n"
)


def _delete_guard_tables() -> list[DocumentTable]:
    """`guard` の検査を持つ行を返す。"""
    return [
        DocumentTable(
            id="rules",
            paths=["docs/rule/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            validators=["guard"],
        )
    ]


def _delete_guard(always: str, needs: str, needed: str) -> list[ScriptEntry]:
    """削除の時点の検査 `guard` の行を返す。"""
    run = [sys.executable, "-c", DELETE_GUARD, always, needs, needed]
    return [ScriptEntry(id="guard", run=run, on=["delete"])]


def test_delete_docs_when_delete_validator_fails(make_env: Callable[..., WriteEnv]) -> None:
    """削除の時点の検査に合格しない（異常系）。"""
    # 準備
    env = make_env(tables=_delete_guard_tables(), validators=_delete_guard("doc-2", "-", "-"))
    targets = [DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2))]
    # 実行・検証
    with pytest.raises(ValidationFailedError) as caught:
        env.delete(targets=targets)
    assert [violation.index for violation in caught.value.violations] == [0]
    assert (env.worktree / "docs/rule/doc-2.yaml").exists()


def test_delete_docs_when_delete_validator_retry(make_env: Callable[..., WriteEnv]) -> None:
    """atomic: false で failed の対象を除いて検査をやり直す（正常系）。"""
    # 準備
    doc_3 = "id: doc-3\nname: 文書 3\n"
    env = make_env(
        {
            "docs/rule/doc-1.yaml": DOC_1,
            "docs/rule/doc-2.yaml": DOC_2,
            "docs/rule/doc-3.yaml": doc_3,
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=_delete_guard_tables(),
        validators=_delete_guard("doc-1", "doc-2", "doc-1"),
    )
    targets = [
        DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1)),
        DeleteTarget(id="doc-2", expected_version=content_hash(DOC_2)),
        DeleteTarget(id="doc-3", expected_version=content_hash(doc_3)),
    ]
    # 実行
    result = env.delete(targets=targets, atomic=False)
    # 検証
    assert [item.status for item in result.results] == ["failed", "failed", "deleted"]
    assert (env.worktree / "docs/rule/doc-1.yaml").exists()
    assert (env.worktree / "docs/rule/doc-2.yaml").exists()
    assert not (env.worktree / "docs/rule/doc-3.yaml").exists()


def _sqlite_env(
    make_env: Callable[..., WriteEnv], make_notes_db: Callable[..., Path]
) -> tuple[WriteEnv, Path]:
    """行 `rules` と `data/notes.db` の行 `notes_db` を持つ配信元の部品と、SQLite のファイルを返す。"""
    from tests.unit.project_index.conftest import notes_db_table

    rules = DocumentTable(
        id="rules", paths=["docs/rule/*.yaml"], schema_path="schemas/rule.schema.yaml"
    )
    env = make_env(tables=[rules, notes_db_table()])
    return env, make_notes_db(env.clone)


def _sqlite_operations() -> list[Operation]:
    """文書 1 の update・`n1` の update・`kind: notes_db` の create の 3 件を返す。"""
    return [
        UpdateOp(
            op="update",
            id="doc-1",
            expected_version=content_hash(DOC_1),
            set={"name": "新しい名前"},
        ),
        UpdateOp(op="update", id="n1", expected_version="000000", set={"title": "書き換え"}),
        CreateOp(op="create", kind="notes_db", data={"id": "n9", "title": "追加"}),
    ]


def test_write_docs_when_sqlite_kind(
    make_env: Callable[..., WriteEnv], make_notes_db: Callable[..., Path]
) -> None:
    """SQLite の行の種類への操作を、適用する前に ReadOnlyKindError で断る（異常系）。"""
    from project_index.shared.errors import ReadOnlyKindError

    # 準備
    env, db = _sqlite_env(make_env, make_notes_db)
    before = db.read_bytes()
    # 実行・検証
    with pytest.raises(ReadOnlyKindError) as raised:
        env.write(operations=_sqlite_operations())
    assert raised.value.positions == ["operations[1]", "operations[2]"]
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == DOC_1
    assert db.read_bytes() == before


def test_write_docs_when_sqlite_kind_not_atomic(
    make_env: Callable[..., WriteEnv], make_notes_db: Callable[..., Path]
) -> None:
    """atomic: false では通る操作だけを書き込む（正常系）。"""
    # 準備
    env, db = _sqlite_env(make_env, make_notes_db)
    before = db.read_bytes()
    # 実行
    result = env.write(operations=_sqlite_operations(), atomic=False)
    # 検証
    assert result.applied is True
    assert [item.status for item in result.results] == ["updated", "failed", "failed"]
    assert "notes_db" in str(result.results[1].errors)
    assert "notes_db" in str(result.results[2].errors)
    assert "新しい名前" in (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert db.read_bytes() == before


def test_write_docs_when_replace_text_matches_sqlite(
    make_env: Callable[..., WriteEnv], make_notes_db: Callable[..., Path]
) -> None:
    """replace_text は SQLite の行の文書を置換の対象にしない（正常系）。"""
    # 準備
    env, db = _sqlite_env(make_env, make_notes_db)
    before = db.read_bytes()
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="id", op="eq", values=["doc-1", "n1"]),
        old="1",
        new="一",
    )
    # 実行
    result = env.write(operations=[operation])
    # 検証
    assert [(item.id, item.status) for item in result.results] == [("doc-1", "updated")]
    assert db.read_bytes() == before


def test_delete_docs_when_sqlite_kind(
    make_env: Callable[..., WriteEnv], make_notes_db: Callable[..., Path]
) -> None:
    """SQLite の行の文書の削除を ReadOnlyKindError で断る（異常系）。"""
    from project_index.shared.errors import ReadOnlyKindError

    # 準備
    env, _db = _sqlite_env(make_env, make_notes_db)
    targets = [
        DeleteTarget(id="doc-1", expected_version=content_hash(DOC_1)),
        DeleteTarget(id="n1", expected_version="000000"),
    ]
    # 実行・検証
    with pytest.raises(ReadOnlyKindError) as raised:
        env.delete(targets=targets)
    assert raised.value.positions == ["targets[1]"]
    assert (env.worktree / "docs/rule/doc-1.yaml").exists()


SPLIT_DOC = "id: doc-1\nname: 文書 1\nitems: [{title: 導入, note: 母が 2,000 万円}]\n"


SPLIT_RECORDS = "items:\n- {id: r0, name: 母が 2,000 万円}\n- id: r1\n  name: 名前 1\n"


def test_write_docs_when_flow_entry_without_value(make_env: Callable[..., WriteEnv]) -> None:
    """フロー形式のマッピングの値の無いエントリを違反にする（異常系）。"""
    # 準備
    records_table = DocumentTable(
        id="records",
        paths=["data/list.yaml"],
        schema_path="schemas/rule.schema.yaml",
        records="items",
    )
    env = make_env(
        {
            "docs/rule/doc-1.yaml": SPLIT_DOC,
            "data/list.yaml": SPLIT_RECORDS,
            "schemas/rule.schema.yaml": SCHEMA,
        },
        tables=[_rules_table(), records_table],
    )
    split = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(SPLIT_DOC), set={"name": "別"}
    )
    other = UpdateOp(
        op="update",
        id="r1",
        expected_version=value_hash({"id": "r1", "name": "名前 1"}),
        set={"name": "名前 2"},
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=[split])
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].items[0].000 万円"
    ]
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == SPLIT_DOC
    result = env.write(operations=[other])
    assert result.results[0].status == "updated"
    assert "名前 2" in (env.worktree / "data/list.yaml").read_text(encoding="utf-8")


def test_write_docs_when_replace_text_flow_entry_without_value(
    make_env: Callable[..., WriteEnv],
) -> None:
    """replace_text で置換した文書の値の無いフローのエントリを違反にする（異常系）。"""
    # 準備
    doc = "id: doc-1\nname: 旧語\nitems: [{title: 導入, note: 母が 2,000 万円}]\n"
    env = make_env(
        {
            "docs/rule/doc-1.yaml": doc,
            "docs/rule/doc-2.yaml": DOC_2,
            "schemas/rule.schema.yaml": SCHEMA,
        }
    )
    operation = ReplaceTextOp(
        op="replace_text",
        filter=Condition(field="id", op="eq", values=["doc-1"]),
        old="旧語",
        new="新語",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=[operation])
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].doc-1#items[0].000 万円"
    ]
    assert (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8") == doc


SPLIT_ITEMS_DOC = "id: doc-1\nname: 文書 1\nitems: [{title: 導入, note: 母が 2,000 万円}]\n"


@pytest.mark.parametrize(
    "changed",
    [{"items[0].title": "変更"}, {"items[0].note": "母が 2,000 万円"}],
    ids=["other_key", "quoted_value"],
)
def test_write_docs_when_flow_split_key_remains(
    make_env: Callable[..., WriteEnv], changed: dict[str, str]
) -> None:
    """同じマッピングの別のキーを変えても、元の文字列で見つけた分かれたキーが残れば違反にする（異常系）。"""
    # 準備
    env = make_env(
        {
            "docs/rule/doc-1.yaml": SPLIT_ITEMS_DOC,
            "docs/rule/doc-2.yaml": DOC_2,
            "schemas/rule.schema.yaml": SCHEMA,
        }
    )
    operation = UpdateOp(
        op="update", id="doc-1", expected_version=content_hash(SPLIT_ITEMS_DOC), set={**changed}
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        env.write(operations=[operation])
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].items[0].000 万円"
    ]
    text = (env.worktree / "docs/rule/doc-1.yaml").read_text(encoding="utf-8")
    assert text == SPLIT_ITEMS_DOC
