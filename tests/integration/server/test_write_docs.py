import datetime
import json
import logging
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import accumulate
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from ruamel.yaml import YAML

from project_index.shared.hashing import content_hash, value_hash
from project_index.shared.narrowing import as_yaml_list
from project_index.shared.runtime import DOCS_WORKERS
from tests.conftest import contents, dig, load_yaml, objects
from tests.integration.server.conftest import (
    DIRECT_RULE_SCHEMA,
    F1_BODY,
    FAILING_SCRIPT,
    FILES_INDEX,
    METADATA_ONLY_FILES,
    NOTE_LIST_SCRIPT,
    NOTE_SCHEMA,
    RULE_ENTRIES,
    RULE_ENTRY_ROW,
    RULE_ENTRY_SCHEMA,
    ServerEnv,
    direct_commit_config,
    loaded_counts,
    lock_parse_store,
    metadata_only_config,
    related_notes_files,
    store_logs,
    wait_for,
    write_related_notes_db,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.shared.json_types import YamlObject, YamlValue
    from tests.integration.server.conftest import DirectCommitSource, SourceSpec, ToolResult


BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"
IDS_AND_GENERATOR = (
    "ids:\n"
    '  format: "{kind}-{slug}"\n'
    "generators:\n"
    "  - id: list\n"
    "    run: [python3, scripts/list.py]\n"
)
LIST_SCRIPT = (
    "import pathlib\n"
    "names = sorted(path.stem for path in pathlib.Path('docs').glob('*.yaml'))\n"
    "out = pathlib.Path('generated')\n"
    "out.mkdir(exist_ok=True)\n"
    "(out / 'list.txt').write_text('\\n'.join(names) + '\\n')\n"
)
AFTER_WRITE_ROW = (
    "  - id: sample\n"
    "    paths: [docs/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "    after_write: [list]\n"
)

RULES_ROW = (
    "  - id: rules\n"
    "    paths: [rules/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    metadata:\n"
    '      tags: "tags[].name"\n'
    '      main_tags: "tags[main].name"\n'
)
RULE_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  tags:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        main: {type: boolean}\n"
)
RULE_DOC = "id: r1\nname: 規約 1\ntags:\n  - {name: a, main: true}\n  - {name: b}\n"
TERM_ROW = "  - id: term\n    paths: [terms/*.yaml]\n    schema: schemas/term.schema.yaml\n"
TERM_SCHEMA = "type: object\nrequired: [id, name]\nproperties:\n  id: {type: string}\n  name: {type: string}\n"


def _version(path: Path) -> str:
    """文書のファイルの今のバージョン（内容のハッシュ）を返す。"""
    return content_hash(path.read_text(encoding="utf-8"))


def _update(doc_id: str, version: str | dict[str, str], **operation: object) -> dict[str, object]:
    """`update` の操作を作る。"""
    return {"op": "update", "id": doc_id, "expected_version": version, **operation}


# 必須の `name` が説明・例を持ち、`count` が型だけを持つスキーマ
HINT_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id:\n"
    "    type: string\n"
    "  name:\n"
    "    type: string\n"
    "    title: 名前\n"
    "    description: 文書の名前\n"
    "    examples: [設定のリファレンス]\n"
    "  description:\n"
    "    type: string\n"
    "  tags:\n"
    "    type: array\n"
    "  count:\n"
    "    type: integer\n"
)


# `$defs.entry` が別のファイルの `summary` を相対パスで指し、`children` で自分自身を指すスキーマ
DEFS_REF_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  entries:\n"
    "    type: array\n"
    "    items: {$ref: '#/$defs/entry'}\n"
    "$defs:\n"
    "  entry:\n"
    "    type: object\n"
    "    properties:\n"
    "      summary: {$ref: 'common.schema.yaml#/$defs/summary'}\n"
    "      children:\n"
    "        type: array\n"
    "        items: {$ref: '#/$defs/entry'}\n"
)
# `$defs.entry` の `summary` が無いファイルを指すスキーマ
MISSING_REF_SCHEMA = DEFS_REF_SCHEMA.replace("common.schema.yaml", "missing.schema.yaml")
# `cwd` の説明を持つ文書の MCP のツール
TOOLS_WITH_CWD = (
    "describe",
    "search_docs",
    "list_match_words",
    "trace_related",
    "list_changes",
    "write_docs",
    "delete_docs",
)
# ツールの入力のスキーマの `cwd` の説明
CWD_DESCRIPTION_TEXT = (
    "作業場所。PreToolUse のフックがセッションの作業場所で上書きするため、指定しても使わない。"
    "ワークツリーを指すときは worktree を指定する"
)
COMMON_SCHEMA = "$defs:\n  summary:\n    type: string\n"
MISSING_REF = "missing.schema.yaml#/$defs/summary"
ENTRIES = [{"summary": "a", "children": [{"summary": "b"}]}]
# 最上位の `tree` が別のファイルの中で循環する定義を指し、中身の違う同じ名前の `$defs.tree` も持つスキーマ
TREE_REF_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  tree: {$ref: 'common.schema.yaml#/$defs/tree'}\n"
    "$defs:\n"
    "  tree: {type: string}\n"
)
TREE_COMMON_SCHEMA = (
    "$defs:\n"
    "  tree:\n"
    "    type: object\n"
    "    properties:\n"
    "      name: {type: string}\n"
    "      children:\n"
    "        type: array\n"
    "        items: {$ref: '#/$defs/tree'}\n"
)
TREE = {"name": "a", "children": [{"name": "b", "children": [{"name": "c"}]}]}


# 最上位の `$ref` と同じ階層に `properties` を持ち、参照先が知らないキーを断るスキーマ
SIBLING_REF_SCHEMA = (
    "$ref: 'common.schema.yaml#/$defs/note'\nproperties:\n  type: {const: effect}\n"
)
SIBLING_COMMON_SCHEMA = (
    "$defs:\n"
    "  note:\n"
    "    type: object\n"
    "    additionalProperties: false\n"
    "    properties:\n"
    "      id: {type: string}\n"
    "      name: {type: string}\n"
    "      type: {type: string}\n"
    "      uses:\n"
    "        type: array\n"
    "        x-key: name\n"
    "        items:\n"
    "          type: object\n"
    "          properties:\n"
    "            name: {type: string}\n"
    "            body: {type: string}\n"
)


# `functions`（`$ref` で `x-key: name` の配列）・`x-key` を持たない `steps`・値が文字列の辞書 `notes` を持つスキーマ
REF_PATH_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  functions: {$ref: '#/$defs/functions'}\n"
    "  steps:\n"
    "    type: array\n"
    "    items: {type: object}\n"
    "  notes:\n"
    "    type: object\n"
    "    additionalProperties: {type: string}\n"
    "$defs:\n"
    "  functions:\n"
    "    type: array\n"
    "    x-key: name\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        process: {type: string}\n"
)
REF_PATH_DOC = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "functions:\n"
    "  - name: load\n"
    "    process: 1 書き出す\n"
    "  - name: save\n"
    "    process: 2 書き出す\n"
    "  - name: save\n"
    "    process: 3 書き出す\n"
    "  - name: items[].name\n"
    "    process: 5 書き出す\n"
    "steps:\n"
    "  - name: a\n"
    "    body: x\n"
    "notes:\n"
    "  main.py の補足: 4 書き出す\n"
    "  a[b]: 6 書き出す\n"
)


def _setup(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    files: dict[str, str] | None = None,
) -> tuple[SourceSpec, ServerEnv, Path]:
    """ワークツリー x を持つ sample を起動し、配信元・環境・ワークツリーを返す。"""
    source = make_source("sample", files)
    worktree = add_worktree(source.folder, "x")
    return source, make_server(source), worktree


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    run_git: Callable[..., str],
) -> None:
    """ワークツリーの文書を set で部分更新する（正常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    target = worktree / "docs" / "doc-1.yaml"
    before = _version(target)
    clone_text = (source.folder / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    commits = run_git(worktree, "rev-list", "--count", "HEAD")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", before, set={"name": "新しい名前"})],
    )
    # 検証
    item = dig(result.data, "results", 0)
    written = load_yaml(target.read_text(encoding="utf-8"))
    assert not result.is_error
    assert result.data["applied"] is True
    assert dig(item, "status") == "updated"
    assert dig(item, "version") != before
    assert "新しい名前" in contents(dig(item, "diff"))
    assert written["name"] == "新しい名前"
    assert written["description"] == "1 件目"
    assert (source.folder / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == clone_text
    assert run_git(worktree, "rev-list", "--count", "HEAD") == commits


def test_normal_when_create(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """create で ids.format の ID の文書を作り、generators を流す（正常系）。"""
    # 準備
    config = sample_config_text(IDS_AND_GENERATOR).replace(
        "  - id: sample\n    paths: [docs/*.yaml]\n    schema: schemas/sample.schema.yaml\n",
        AFTER_WRITE_ROW,
    )
    files = sample_file_set(**{"project-index.yaml": config, "scripts/list.py": LIST_SCRIPT})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            {
                "op": "create",
                "kind": "sample",
                "data": {"name": "文書 3", "description": "3 件目"},
            }
        ],
    )
    # 検証
    item = dig(result.data, "results", 0)
    created = worktree / "docs" / f"{dig(item, 'id')}.yaml"
    assert not result.is_error
    assert dig(item, "status") == "created"
    assert dig(item, "id") == "sample-3"
    assert dig(item, "version")
    assert created.is_file()
    assert str(dig(item, "id")) in (worktree / "generated" / "list.txt").read_text(encoding="utf-8")


def test_normal_when_kind_added_in_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
) -> None:
    """ワークツリーの設定に追加した種類で作る（正常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    # ワークツリーの設定にだけ種類 term を追加し、commit しない
    (worktree / "project-index.yaml").write_text(sample_config_text(TERM_ROW), encoding="utf-8")
    (worktree / "schemas" / "term.schema.yaml").write_text(TERM_SCHEMA, encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[{"op": "create", "kind": "term", "id": "t1", "data": {"name": "用語 1"}}],
    )
    # 検証
    item = dig(result.data, "results", 0)
    assert not result.is_error
    assert dig(item, "status") == "created"
    assert dig(item, "id") == "t1"
    assert dig(item, "version")
    assert (worktree / "terms" / "t1.yaml").is_file()
    assert not (source.folder / "terms").exists()


# 関連の要素の `refs` を文字列の並びで持つスキーマ（タグ v1）と、オブジェクトの並びで持つスキーマ（タグ v2）
REF_SCHEMA_V1 = (
    "type: object\n"
    "required: [id]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  refs:\n"
    "    type: array\n"
    "    items: {type: string}\n"
)
REF_SCHEMA_V2 = (
    "type: object\n"
    "required: [id]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  refs:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      required: [to, type]\n"
    "      properties:\n"
    "        to: {type: string}\n"
    "        type: {type: string}\n"
)


def _ref_config(ref: str) -> str:
    """種類 note のスキーマに、配信元 schemas の `ref` のリビジョンを指す配信元の設定の YAML を作る。"""
    return (
        "name: sample\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: note\n"
        "    paths: [notes/*.yaml]\n"
        "    schema:\n"
        "      source: schemas\n"
        "      path: schemas/note.schema.yaml\n"
        f"      ref: {ref}\n"
    )


def test_normal_when_schema_ref_changed_in_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    run_git: Callable[..., str],
    commit_all: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定でスキーマの参照を変えた種類を検査する（正常系）。"""
    # 準備
    schemas = make_source(
        "schemas",
        {
            "project-index.yaml": (
                "name: schemas\ndocuments:\n  - id: note\n    paths: [notes/*.yaml]\n"
                "    schema: schemas/note.schema.yaml\n"
            ),
            "schemas/note.schema.yaml": REF_SCHEMA_V1,
        },
    )
    run_git(schemas.folder, "tag", "v1")
    commit_all(schemas.folder, {"schemas/note.schema.yaml": REF_SCHEMA_V2})
    run_git(schemas.folder, "tag", "v2")
    source = make_source(
        "sample",
        {
            "project-index.yaml": _ref_config("v1"),
            "notes/a.yaml": "id: a\nname: A\n",
            "notes/b.yaml": "id: b\nname: B\n",
        },
    )
    changed = add_worktree(source.folder, "x")
    unchanged = add_worktree(source.folder, "y")
    # ワークツリー x の設定だけ v2 を指し、commit しない
    (changed / "project-index.yaml").write_text(_ref_config("v2"), encoding="utf-8")
    env = make_server(source, schemas)
    # ワークツリーの設定を読み直すときに、参照先の配信元 schemas をこの端末の設定から引かせる
    monkeypatch.setenv("PROJECT_INDEX_CONFIG", str(env.settings_path))
    # クローン本体を指す呼び出しで、起動時の v1 のスキーマを解かせておく
    env.call("search_docs", cwd=str(source.folder), format="json")
    objects = [{"to": "b", "type": "references"}]
    # 実行
    as_objects = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(changed),
        operations=[_update("a", _version(changed / "notes" / "a.yaml"), set={"refs": objects})],
    )
    as_strings = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(changed),
        operations=[_update("a", _version(changed / "notes" / "a.yaml"), set={"refs": ["b"]})],
    )
    in_unchanged = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(unchanged),
        operations=[_update("a", _version(unchanged / "notes" / "a.yaml"), set={"refs": ["b"]})],
    )
    # 検証
    assert not as_objects.is_error
    assert as_objects.data["applied"] is True
    assert dig(as_objects.data, "results", 0, "status") == "updated"
    assert load_yaml((changed / "notes" / "a.yaml").read_text(encoding="utf-8"))["refs"] == objects
    assert as_strings.is_error
    assert "ValidationFailedError" in as_strings.text
    assert "is not of type 'object'" in as_strings.text
    assert not in_unchanged.is_error
    assert in_unchanged.data["applied"] is True
    assert load_yaml((unchanged / "notes" / "a.yaml").read_text(encoding="utf-8"))["refs"] == ["b"]


def test_normal_when_operations_combined(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """unset・add_to・remove_from・text_edits と replace を当てる（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1", "文書 1", description="元の概要文", tags=["a", "b"], weight=3
            )
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update(
                "doc-1",
                _version(first),
                unset=["weight"],
                add_to={"tags": ["c"]},
                remove_from={"tags": ["a"]},
                text_edits=[{"field": "description", "old": "元の", "new": "新しい"}],
            ),
            {
                "op": "replace",
                "id": "doc-2",
                "expected_version": _version(second),
                "data": {"id": "doc-2", "name": "置き換え後"},
            },
        ],
    )
    # 検証
    doc_1 = load_yaml(first.read_text(encoding="utf-8"))
    doc_2 = load_yaml(second.read_text(encoding="utf-8"))
    assert [dig(item, "status") for item in as_yaml_list(dig(result.data, "results"))] == [
        "updated",
        "replaced",
    ]
    assert "weight" not in doc_1
    assert doc_1["tags"] == ["b", "c"]
    assert doc_1["description"] == "新しい概要文"
    assert doc_2 == {"id": "doc-2", "name": "置き換え後"}


def test_normal_when_dry_run(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """dry_run: true で検証と差分だけを返す（正常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"name": "新しい名前"})],
        dry_run=True,
    )
    # 検証
    assert result.data["applied"] is False
    assert "新しい名前" in contents(dig(result.data, "results", 0, "diff"))
    assert target.read_text(encoding="utf-8") == before


def test_normal_when_not_atomic(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """atomic: false で通る操作だけを書き、失敗を添字つきで返す（正常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    second_before = second.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-1", _version(first), set={"name": "新しい名前"}),
            _update("doc-2", _version(second), unset=["name"]),
        ],
        atomic=False,
    )
    # 検証
    results = as_yaml_list(result.data["results"])
    assert not result.is_error
    assert result.data["applied"] is True
    assert [dig(item, "status") for item in results] == ["updated", "failed"]
    assert dig(results, 1, "errors", 0, "path")
    assert dig(results, 1, "errors", 0, "rule")
    assert dig(results, 1, "errors", 0, "fix")
    assert load_yaml(first.read_text(encoding="utf-8"))["name"] == "新しい名前"
    assert second.read_text(encoding="utf-8") == second_before


def test_normal_when_non_git_source(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """Git 管理外の配信元に書き、created・updated を付ける（正常系）。"""
    # 準備
    sample = make_source("sample")
    memo_config = sample_config_text('ids:\n  format: "{kind}-{slug}"\n', name="memo")
    memo = make_source(
        "memo",
        sample_file_set(**{"project-index.yaml": memo_config}),
        git=False,
        scope_read=[sample.folder],
        scope_write=[sample.folder],
    )
    env = make_server(sample, memo)
    # 実行
    created = env.call(
        "write_docs",
        cwd=str(sample.folder),
        source="memo",
        operations=[{"op": "create", "kind": "sample", "data": {"name": "メモ 1"}}],
    )
    target = memo.folder / "docs" / f"{dig(created.data, 'results', 0, 'id')}.yaml"
    first = load_yaml(target.read_text(encoding="utf-8"))
    updated = env.call(
        "write_docs",
        cwd=str(sample.folder),
        source="memo",
        operations=[
            _update(
                str(dig(created.data, "results", 0, "id")),
                str(dig(created.data, "results", 0, "version")),
                set={"description": "追記"},
            )
        ],
    )
    second = load_yaml(target.read_text(encoding="utf-8"))
    # 検証
    assert dig(created.data, "results", 0, "status") == "created"
    assert first["created"]
    assert first["updated"]
    assert dig(updated.data, "results", 0, "status") == "updated"
    assert second["created"] == first["created"]
    assert str(second["updated"]) > str(first["updated"])


ITEMS_ROWS = (
    "  - id: items\n"
    "    paths: [items/*.yaml]\n"
    "    schema: schemas/items.schema.yaml\n"
    "    write_dates: false\n"
    "  - id: memos\n"
    "    paths: [memos/*.yaml]\n"
    "    schema: schemas/memos.schema.yaml\n"
)
ITEMS_SCHEMA = (
    "type: object\n"
    "additionalProperties: false\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  description: {type: string}\n"
    "  related:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        to: {type: string}\n"
    "        type: {type: string}\n"
)
ITEM_1 = "id: i1\nname: I1\ndescription: 旧語\nrelated:\n  - to: m1\n    type: references\n"


def test_normal_when_non_git_source_without_dates(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`write_dates: false` の種類の文書は、どの操作で書き換えても日時を付けない（正常系）。"""
    # 準備
    sample = make_source("sample")
    memo = make_source(
        "memo",
        sample_file_set(
            **{
                "project-index.yaml": sample_config_text(ITEMS_ROWS, name="memo"),
                "schemas/items.schema.yaml": ITEMS_SCHEMA,
                "schemas/memos.schema.yaml": "type: object\n",
                "items/i1.yaml": ITEM_1,
                "memos/m1.yaml": "id: m1\nname: M1\n",
            }
        ),
        git=False,
        scope_read=[sample.folder],
        scope_write=[sample.folder],
    )
    env = make_server(sample, memo)
    common = {"cwd": str(sample.folder), "source": "memo"}
    items = memo.folder / "items"
    memos = memo.folder / "memos"
    # 実行
    created = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "items", "data": {"id": "i2", "name": "I2"}}],
    )
    updated = env.call(
        "write_docs",
        **common,
        operations=[_update("i1", _version(items / "i1.yaml"), set={"name": "I1b"})],
    )
    replaced = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "replace",
                "id": "i1",
                "expected_version": _version(items / "i1.yaml"),
                "data": load_yaml(ITEM_1),
            }
        ],
    )
    renamed = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "rename",
                "id": "i1",
                "expected_version": _version(items / "i1.yaml"),
                "new_id": "i9",
            }
        ],
    )
    memo_renamed = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "rename",
                "id": "m1",
                "expected_version": _version(memos / "m1.yaml"),
                "new_id": "m9",
            }
        ],
    )
    text_replaced = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "replace_text",
                "filter": {"field": "kind", "op": "eq", "values": ["items"]},
                "old": "旧語",
                "new": "新語",
            }
        ],
    )
    memo_created = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "memos", "data": {"id": "m2", "name": "M2"}}],
    )
    # 検証
    results = [created, updated, replaced, renamed, memo_renamed, text_replaced, memo_created]
    assert [result.is_error for result in results] == [False] * 7
    assert [result.data["applied"] for result in results] == [True] * 7
    assert all(
        dig(row, "status") != "failed"
        for result in results
        for row in as_yaml_list(dig(result.data, "results"))
    )
    item_2 = load_yaml((items / "i2.yaml").read_text(encoding="utf-8"))
    item_9 = load_yaml((items / "i9.yaml").read_text(encoding="utf-8"))
    memo_9 = load_yaml((memos / "m9.yaml").read_text(encoding="utf-8"))
    memo_2 = load_yaml((memos / "m2.yaml").read_text(encoding="utf-8"))
    assert sorted(item_2) == ["id", "name"]
    assert sorted(item_9) == ["description", "id", "name", "related"]
    assert item_9["description"] == "新語"
    assert item_9["related"] == [{"to": "m9", "type": "references"}]
    assert memo_9["updated"]
    assert memo_2["created"]
    assert memo_2["updated"]


def test_error_when_validation_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """1 件でも検査に通らなければ何も書かない（異常系）。"""
    # 準備
    files = sample_file_set(**{"schemas/sample.schema.yaml": HINT_SCHEMA})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    first_before = first.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-1", _version(first), set={"name": "新しい名前"}),
            _update("doc-2", _version(second), unset=["name"], set={"count": "3"}),
        ],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[1]" in result.text
    assert "name" in result.text
    assert "fix" in result.text
    assert "count" in result.text
    # `unset` した `name` の違反だけが、スキーマの title・description・examples を持つ
    assert result.text.count("schema:") == 1
    assert "title: 名前" in result.text
    assert "description: 文書の名前" in result.text
    assert "- 設定のリファレンス" in result.text
    assert "x-rules" not in result.text
    assert first.read_text(encoding="utf-8") == first_before


def test_error_when_source_not_writable(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """scope.write に当たらない作業場所からの書き込みを断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    env = make_server(sample, notes)
    target = notes.folder / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(sample.folder),
        source="notes",
        operations=[_update("doc-1", _version(target), set={"name": "新しい名前"})],
    )
    # 検証
    assert result.is_error
    assert "SourceNotWritableError" in result.text
    assert "notes" in result.text
    assert "sample" in result.text
    assert target.read_text(encoding="utf-8") == before


def test_error_when_target_is_clone(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """Git の配信元のクローン本体には書かない（異常系）。"""
    # 準備
    source, env, _ = _setup(make_source, make_server, add_worktree)
    target = source.folder / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        operations=[_update("doc-1", _version(target), set={"name": "新しい名前"})],
    )
    # 検証
    assert result.is_error
    assert "TargetIsCloneError" in result.text
    assert "worktree" in result.text
    assert target.read_text(encoding="utf-8") == before


def test_error_when_target_is_clone_and_config_in_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """配信元の設定をワークツリーから読んでいても、返すクローン本体のパスはワークツリーの親のクローン本体（異常系）。"""
    # 準備
    source = make_source("sample")
    worktree_y = add_worktree(source.folder, "y")
    env = make_server(
        replace(
            source,
            config=[worktree_y / "project-index.yaml"],
            scope_write=[source.folder],
        )
    )
    clone_target = source.folder / "docs" / "doc-1.yaml"
    worktree_target = worktree_y / "docs" / "doc-1.yaml"
    clone_before = clone_target.read_text(encoding="utf-8")
    worktree_before = worktree_target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        source="sample",
        cwd=str(source.folder),
        operations=[_update("doc-1", _version(clone_target), set={"name": "新しい名前"})],
    )
    # 検証
    assert result.is_error
    assert "TargetIsCloneError" in result.text
    assert f"{source.folder} はクローン本体です" in result.text
    assert str(worktree_y) not in result.text
    assert clone_target.read_text(encoding="utf-8") == clone_before
    assert worktree_target.read_text(encoding="utf-8") == worktree_before


def test_error_when_version_mismatch(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_doc_text: Callable[..., str],
) -> None:
    """読んだときのバージョンでは、直接編集した内容を上書きしない（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    target = worktree / "docs" / "doc-1.yaml"
    read_version = _version(target)
    arguments = {"cwd": str(source.folder), "worktree": str(worktree), "session_id": "s1"}
    env.call(
        "search_docs",
        filter={"field": "id", "op": "eq", "values": ["doc-1"]},
        view="full",
        **arguments,
    )
    edited = sample_doc_text("doc-1", "文書 1", description="直接編集した概要文", tags=["a"])
    target.write_text(edited, encoding="utf-8")
    # 実行
    mismatch = env.call(
        "write_docs",
        operations=[_update("doc-1", read_version, set={"name": "新しい名前"})],
        **arguments,
    )
    retried = env.call(
        "write_docs",
        operations=[_update("doc-1", _version(target), set={"name": "新しい名前"})],
        **arguments,
    )
    # 検証
    written = load_yaml(target.read_text(encoding="utf-8"))
    assert mismatch.is_error
    assert "VersionMismatchError" in mismatch.text
    assert _version_of(edited) in mismatch.text
    assert "直接編集した概要文" in mismatch.text
    assert dig(retried.data, "results", 0, "status") == "updated"
    assert written["name"] == "新しい名前"
    assert written["description"] == "直接編集した概要文"


def _version_of(text: str) -> str:
    """文書の内容のバージョンを返す。"""
    return content_hash(text)


def _edit(field: str) -> dict[str, str]:
    """`書き出す` を `保存する` に置き換える `text_edits` の 1 件を作る。"""
    return {"field": field, "old": "書き出す", "new": "保存する"}


def test_normal_when_text_edits_ref_path(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """参照の型の項目のパスで、x-key の値で指した配列の要素の中の文字列の一部を置き換える（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": REF_PATH_SCHEMA, "docs/doc-1.yaml": REF_PATH_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    first = env.call(
        "write_docs",
        operations=[
            _update("doc-1", _version(path), text_edits=[_edit("#functions[save].process")])
        ],
        **arguments,
    )
    after_first = load_yaml(path.read_text(encoding="utf-8"))
    second = env.call(
        "write_docs",
        operations=[
            _update("doc-1", _version(path), text_edits=[_edit("#functions[save#2].process")])
        ],
        **arguments,
    )
    after_second = load_yaml(path.read_text(encoding="utf-8"))
    before_third = path.read_text(encoding="utf-8")
    third = env.call(
        "write_docs",
        operations=[
            _update("doc-1", _version(path), text_edits=[_edit("functions[save].process")])
        ],
        **arguments,
    )
    after_third = path.read_text(encoding="utf-8")
    fourth = env.call(
        "write_docs",
        operations=[_update("doc-1", _version(path), text_edits=[_edit("#notes[main.py の補足]")])],
        **arguments,
    )
    after_fourth = load_yaml(path.read_text(encoding="utf-8"))
    fifth = env.call(
        "write_docs",
        operations=[
            _update("doc-1", _version(path), text_edits=[_edit("#functions[items[].name].process")])
        ],
        **arguments,
    )
    after_fifth = load_yaml(path.read_text(encoding="utf-8"))
    sixth = env.call(
        "write_docs",
        operations=[_update("doc-1", _version(path), text_edits=[_edit("#notes[a[b]]")])],
        **arguments,
    )
    after_sixth = load_yaml(path.read_text(encoding="utf-8"))
    # 検証
    assert [dig(item, "status") for item in as_yaml_list(dig(first.data, "results"))] == ["updated"]
    assert [dig(item, "process") for item in as_yaml_list(dig(after_first, "functions"))] == [
        "1 書き出す",
        "2 保存する",
        "3 書き出す",
        "5 書き出す",
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(second.data, "results"))] == [
        "updated"
    ]
    assert [dig(item, "process") for item in as_yaml_list(dig(after_second, "functions"))] == [
        "1 書き出す",
        "2 保存する",
        "3 保存する",
        "5 書き出す",
    ]
    assert third.is_error
    assert "text_edits[0].field" in third.text
    assert "文字列ではない項目は置き換えられません" in third.text
    # fix: x-key の値で指す書き方・位置で指す書き方・配列とオブジェクトを書き換える操作
    assert "#functions[save].process" in third.text
    assert "flows[35].expected[2]" in third.text
    assert "`set`・`add_to`・`remove_from`" in third.text
    assert after_third == before_third
    assert [dig(item, "status") for item in as_yaml_list(dig(fourth.data, "results"))] == [
        "updated"
    ]
    assert after_fourth["notes"] == {"main.py の補足": "4 保存する", "a[b]": "6 書き出す"}
    assert [dig(item, "status") for item in as_yaml_list(dig(fifth.data, "results"))] == ["updated"]
    assert [dig(item, "process") for item in as_yaml_list(dig(after_fifth, "functions"))] == [
        "1 書き出す",
        "2 保存する",
        "3 保存する",
        "5 保存する",
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(sixth.data, "results"))] == ["updated"]
    assert after_sixth["notes"] == {"main.py の補足": "4 保存する", "a[b]": "6 保存する"}


@pytest.mark.parametrize(
    ("field", "message"),
    [
        pytest.param("#steps[a].body", "x-key を持たない配列です", id="no_x_key"),
        pytest.param(
            "#functions[missing].process", "name が missing の要素がありません", id="missing"
        ),
        pytest.param("#functions[save#3].process", "name が save の要素は 2 個です", id="order"),
        pytest.param("#notes[missing]", "キー missing がありません", id="no_key"),
        pytest.param(
            "#functions[save[1].process", "記載方法が誤っています", id="unbalanced_brackets"
        ),
    ],
)
def test_error_when_text_edits_ref_path_unresolved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    field: str,
    message: str,
) -> None:
    """x-key の無い配列・該当する要素の無い値・無い順番・無いキーを指すパスと、`[...]` の中の `[` `]` の対応が取れない参照の型の項目のパスを断る（異常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": REF_PATH_SCHEMA, "docs/doc-1.yaml": REF_PATH_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    before = path.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(path), text_edits=[_edit(field)])],
    )
    # 検証
    assert result.is_error
    assert "text_edits[0].field" in result.text
    assert message in result.text
    # fix: x-key の値で指す書き方・位置で指す書き方・配列とオブジェクトを書き換える操作
    assert "#functions[save].process" in result.text
    assert "flows[35].expected[2]" in result.text
    assert "`set`・`add_to`・`remove_from`" in result.text
    assert path.read_text(encoding="utf-8") == before


MODELS_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  models:\n"
    "    type: array\n"
    "    x-key: name\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        properties:\n"
    "          type: array\n"
    "          items: {type: string}\n"
)
MODELS_DOC = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "models:\n"
    "  - name: Row\n"
    "    properties: [a]\n"
    "  - name: Col\n"
    "    properties: [b]\n"
)


def test_normal_when_add_to_ref_path(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """add_to・remove_from のキーの参照の型の項目のパスで、x-key の値で指した要素の中の配列へ追加・削除し、unset の要素の参照の型の項目のパスで項目を削除する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": MODELS_SCHEMA, "docs/doc-1.yaml": MODELS_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}

    def _call(**operation: object) -> ToolResult:
        return env.call(
            "write_docs", operations=[_update("doc-1", _version(path), **operation)], **arguments
        )

    # 実行
    first = _call(add_to={"#models[Row].properties": ["c"]})
    after_first = load_yaml(path.read_text(encoding="utf-8"))
    second = _call(remove_from={"#models[Row].properties": ["a"]})
    after_second = load_yaml(path.read_text(encoding="utf-8"))
    before_errors = path.read_text(encoding="utf-8")
    third = _call(add_to={"models[Row].properties": ["d"]})
    fourth = _call(add_to={"#models[Zzz].properties": ["d"]})
    fifth = _call(add_to={"#models[Row].name": ["d"]})
    after_errors = path.read_text(encoding="utf-8")
    sixth = _call(unset=["#models[Col].properties"])
    after_sixth = load_yaml(path.read_text(encoding="utf-8"))
    before_unset_errors = path.read_text(encoding="utf-8")
    seventh = _call(unset=["models[Row].properties"])
    eighth = _call(unset=["#models[Zzz].properties"])
    after_unset_errors = path.read_text(encoding="utf-8")
    # 検証
    assert [dig(item, "status") for item in as_yaml_list(dig(first.data, "results"))] == ["updated"]
    assert after_first["models"] == [
        {"name": "Row", "properties": ["a", "c"]},
        {"name": "Col", "properties": ["b"]},
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(second.data, "results"))] == [
        "updated"
    ]
    assert after_second["models"] == [
        {"name": "Row", "properties": ["c"]},
        {"name": "Col", "properties": ["b"]},
    ]
    assert third.is_error
    assert "operations[0].add_to.models[Row].properties" in third.text
    assert fourth.is_error
    assert "operations[0].add_to.#models[Zzz].properties" in fourth.text
    assert fifth.is_error
    assert "operations[0].add_to.#models[Row].name" in fifth.text
    assert after_errors == before_errors
    assert [dig(item, "status") for item in as_yaml_list(dig(sixth.data, "results"))] == ["updated"]
    assert after_sixth["models"] == [
        {"name": "Row", "properties": ["c"]},
        {"name": "Col"},
    ]
    assert seventh.is_error
    assert "operations[0].unset.models[Row].properties" in seventh.text
    assert eighth.is_error
    assert "operations[0].unset.#models[Zzz].properties" in eighth.text
    assert after_unset_errors == before_unset_errors


SET_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  models:\n"
    "    type: array\n"
    "    x-key: name\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        properties:\n"
    "          type: array\n"
    "          items: {type: string}\n"
    "        label: {type: string}\n"
    "        meta: {type: object}\n"
    "  steps:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        body: {type: string}\n"
    "  notes:\n"
    "    type: object\n"
    "    additionalProperties: {type: string}\n"
)
SET_DOC = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "models:\n"
    "  - name: Row\n"
    "    properties: [a]\n"
    "    meta:\n"
    "      x: 1\n"
    "  - name: Col\n"
    "    properties: [b]\n"
    "steps:\n"
    "  - name: a\n"
    "    body: x\n"
    "notes:\n"
    "  main: m\n"
)


def test_normal_when_set_ref_path(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """set のキーの参照の型の項目のパスで、x-key の値で指した要素に今は無いキーを追加し、解決できないキーを断る（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": SET_SCHEMA, "docs/doc-1.yaml": SET_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}

    def _call(**operation: object) -> ToolResult:
        return env.call(
            "write_docs", operations=[_update("doc-1", _version(path), **operation)], **arguments
        )

    # 実行
    before_first = path.read_text(encoding="utf-8").splitlines()
    first = _call(set={"#models[Col].label": "l"})
    after_first_lines = path.read_text(encoding="utf-8").splitlines()
    second = _call(set={"#models[Col].label": "m"})
    third = _call(set={"#models[Row].meta": {"y": 2}})
    after_third = load_yaml(path.read_text(encoding="utf-8"))
    before_errors = path.read_text(encoding="utf-8")
    fourth = _call(set={"models[Col].label": "n"})
    fifth = _call(set={"#models[Zzz].label": "n"})
    sixth = _call(set={"#steps[a].body": "n"})
    seventh = _call(set={"#models[Col#2].label": "n"})
    eighth = _call(set={"#models[Col].other.label": "n"})
    after_errors = path.read_text(encoding="utf-8")
    ninth = _call(set={"#notes[a.b]": "v"})
    after_ninth = load_yaml(path.read_text(encoding="utf-8"))
    # 検証
    assert [dig(item, "status") for item in as_yaml_list(dig(first.data, "results"))] == ["updated"]
    assert [line for line in after_first_lines if line not in before_first] == ["    label: l"]
    assert len(after_first_lines) == len(before_first) + 1
    assert [dig(item, "status") for item in as_yaml_list(dig(second.data, "results"))] == [
        "updated"
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(third.data, "results"))] == ["updated"]
    assert after_third["models"] == [
        {"name": "Row", "properties": ["a"], "meta": {"x": 1, "y": 2}},
        {"name": "Col", "properties": ["b"], "label": "m"},
    ]
    assert fourth.is_error
    assert "operations[0].set.models[Col].label" in fourth.text
    assert "`#` で始めて x-key の値で要素を指してください" in fourth.text
    assert fifth.is_error
    assert "operations[0].set.#models[Zzz].label" in fifth.text
    assert "name が Zzz の要素がありません" in fifth.text
    assert sixth.is_error
    assert "x-key を持たない配列です" in sixth.text
    assert seventh.is_error
    assert "name が Col の要素は 1 個です" in seventh.text
    assert eighth.is_error
    assert "にキー other がありません" in eighth.text
    assert after_errors == before_errors
    assert [dig(item, "status") for item in as_yaml_list(dig(ninth.data, "results"))] == ["updated"]
    assert after_ninth["notes"] == {"main": "m", "a.b": "v"}


FLOWS_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  flows:\n"
    "    type: array\n"
    "    x-key: name\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        name: {type: string}\n"
    "        summary: {type: string}\n"
    "  notes:\n"
    "    type: array\n"
    "    items: {type: string}\n"
)
FLOWS_DOC = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "flows:\n"
    "  - name: 正常系\n"
    "    summary: s1\n"
    "  - name: 異常系\n"
    "    summary: s2\n"
    "  - name: 準正常系\n"
    "    summary: s3\n"
    "notes: [a]\n"
)


def test_normal_when_remove_from_x_key(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """remove_from で x-key を持つ配列の要素を x-key の値と要素のオブジェクトで指して削除し、削除する要素が無い値を断る。同じ操作の add_to は remove_from の後に当てる（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": FLOWS_SCHEMA, "docs/doc-1.yaml": FLOWS_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}

    def _call(**operation: object) -> ToolResult:
        return env.call(
            "write_docs", operations=[_update("doc-1", _version(path), **operation)], **arguments
        )

    # 実行
    version_before = _version(path)
    first = _call(remove_from={"flows": ["異常系"]})
    after_first = load_yaml(path.read_text(encoding="utf-8"))
    second = _call(remove_from={"flows": [{"name": "準正常系", "summary": "s3"}]})
    after_second = load_yaml(path.read_text(encoding="utf-8"))
    before_error = path.read_text(encoding="utf-8")
    third = _call(remove_from={"flows": ["正常系", "無い名前"]})
    after_error = path.read_text(encoding="utf-8")
    fourth = _call(remove_from={"notes": ["z"]})
    after_fourth = load_yaml(path.read_text(encoding="utf-8"))
    fifth = _call(
        remove_from={"flows": ["正常系", {"name": "正常系", "summary": "s1"}]},
        add_to={"flows": [{"name": "正常系", "summary": "s9"}]},
    )
    after_fifth = load_yaml(path.read_text(encoding="utf-8"))
    # 検証
    assert [dig(item, "status") for item in as_yaml_list(dig(first.data, "results"))] == ["updated"]
    assert str(dig(first.data, "results", 0, "version")) != version_before
    assert after_first["flows"] == [
        {"name": "正常系", "summary": "s1"},
        {"name": "準正常系", "summary": "s3"},
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(second.data, "results"))] == [
        "updated"
    ]
    assert after_second["flows"] == [{"name": "正常系", "summary": "s1"}]
    assert third.is_error
    assert "operations[0].remove_from.flows" in third.text
    assert "無い名前" in third.text
    assert after_error == before_error
    assert [dig(item, "status") for item in as_yaml_list(dig(fourth.data, "results"))] == [
        "updated"
    ]
    assert after_fourth["notes"] == ["a"]
    assert [dig(item, "status") for item in as_yaml_list(dig(fifth.data, "results"))] == ["updated"]
    assert after_fifth["flows"] == [{"name": "正常系", "summary": "s9"}]


def test_error_when_unknown_kind(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """配信元に無い kind の create を断る（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    files = sorted(path.name for path in (worktree / "docs").iterdir())
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[{"op": "create", "kind": "no-such-kind", "data": {"name": "x"}}],
    )
    # 検証
    assert result.is_error
    assert "UnknownKindError" in result.text
    assert "no-such-kind" in result.text
    assert "sample" in result.text
    assert sorted(path.name for path in (worktree / "docs").iterdir()) == files


def test_error_when_kind_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """行に閉じる違反で除外した行の種類の create を、違反したキーのパスと理由を添えて断る（異常系）。"""
    # 準備
    source = make_source("partial", partial_file_set())
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    files = sorted(path.name for path in (worktree / "specs").iterdir())
    specs = {"op": "create", "kind": "specs", "data": {"id": "spec-2", "name": "仕様 2"}}
    rules = {"op": "create", "kind": "rules", "data": {"id": "rule-2", "name": "規約 2"}}
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[specs]
    )
    mixed = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[specs, rules],
        atomic=False,
    )
    # 検証
    assert result.is_error
    assert "KindNotServedError" in result.text
    assert "specs" in result.text
    assert "documents[1].schema" in result.text
    assert sorted(path.name for path in (worktree / "specs").iterdir()) == files
    assert [dig(item, "status") for item in as_yaml_list(dig(mixed.data, "results"))] == [
        "failed",
        "created",
    ]
    assert (worktree / "rules" / "rule-2.yaml").is_file()


def test_error_when_document_not_found(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """無い id の update を断る（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-l", "000000", set={"name": "x"})],
    )
    # 検証
    assert result.is_error
    assert "DocumentNotFoundError" in result.text
    assert "doc-l" in result.text
    assert "doc-1" in result.text


def test_error_when_invalid_argument(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """件数の上限・必須のキー・text_edits の一致を確かめる（異常系）。"""
    # 準備
    files = sample_file_set(
        **{"docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", description="重複 重複")}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}
    version = _version(target)
    # 実行
    too_many = env.call(
        "write_docs",
        operations=[_update("doc-1", version, set={"name": "x"})] * 51,
        **arguments,
    )
    no_version = env.call(
        "write_docs",
        operations=[{"op": "update", "id": "doc-1", "set": {"name": "x"}}],
        **arguments,
    )
    ambiguous = env.call(
        "write_docs",
        operations=[
            _update(
                "doc-1",
                version,
                text_edits=[{"field": "description", "old": "重複", "new": "一意"}],
            )
        ],
        **arguments,
    )
    # 検証
    assert too_many.is_error
    assert "50" in too_many.text
    assert no_version.is_error
    assert "operations[0].expected_version" in no_version.text
    assert ambiguous.is_error
    assert "2" in ambiguous.text
    assert "replace_all" in ambiguous.text
    assert target.read_text(encoding="utf-8") == before


def test_error_when_source_not_served(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """起動時の検証で外した配信元への書き込みを断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source(
        "broken",
        {"project-index.yaml": BROKEN_CONFIG},
        scope_read=[sample.folder],
        scope_write=[sample.folder],
    )
    env = make_server(sample, broken)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(sample.folder),
        source="broken",
        operations=[_update("doc-1", "000000", set={"name": "x"})],
    )
    # 検証
    assert result.is_error
    assert "SourceNotServedError" in result.text
    assert "broken" in result.text
    assert "documents[0].paths" in result.text


def test_error_when_worktree_not_matched(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """worktrees に当たらない worktree を断る（異常系）。"""
    # 準備
    source, env, _ = _setup(make_source, make_server, add_worktree)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(elsewhere),
        operations=[_update("doc-1", "000000", set={"name": "x"})],
    )
    # 検証
    assert result.is_error
    assert "WorktreeNotMatchedError" in result.text
    assert str(elsewhere) in result.text
    assert ".claude/worktrees" in result.text
    assert list(elsewhere.iterdir()) == []


def test_error_when_worktree_path_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """絶対パスでない・存在しない worktree を、ほかのワークツリーに読み替えずに断り、何も書かない（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    monkeypatch.chdir(worktree)
    target = worktree / "docs" / "doc-1.yaml"
    missing = worktree / "nope" / "foo"
    unknown = worktree.parent / "none"
    clone_status = run_git(source.folder, "status", "--porcelain")
    arguments = {
        "cwd": str(source.folder),
        "operations": [_update("doc-1", _version(target), set={"name": "新しい名前"})],
    }
    # 実行
    by_relative = env.call("write_docs", worktree="bug/foo", **arguments)
    by_missing = env.call("write_docs", worktree=str(missing), **arguments)
    by_unknown = env.call("write_docs", worktree=str(unknown), **arguments)
    statuses = [run_git(folder, "status", "--porcelain") for folder in (source.folder, worktree)]
    worktrees = [path.name for path in worktree.parent.iterdir()]
    by_folder = env.call("write_docs", worktree=str(target.parent), **arguments)
    # 検証
    errors = [by_relative, by_missing, by_unknown]
    assert [result.is_error for result in errors] == [True, True, True]
    assert [result.text.splitlines()[0] for result in errors] == [
        "WorktreeNotMatchedError: worktree に指定した bug/foo は、絶対パスではありません",
        f"WorktreeNotMatchedError: worktree に指定した {missing} は、存在しません",
        f"WorktreeNotMatchedError: worktree に指定した {unknown} は、存在しません",
    ]
    assert ["絶対パスを指定してください" in result.text for result in errors] == [True, True, True]
    assert statuses == [clone_status, ""]
    assert worktrees == ["x"]
    assert not by_folder.is_error, by_folder.text
    assert by_folder.data["applied"] is True
    assert "name: 新しい名前" in target.read_text(encoding="utf-8")


def test_error_when_placement_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """create で決めた配置先のファイル名が exclude に当たるとき、何も書かずに断る（異常系）。"""
    # 準備
    rule_row = (
        "  - id: rule\n"
        "    paths: [docs/rule/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    exclude: [index.yaml]\n"
    )
    files = sample_file_set(**{"project-index.yaml": sample_config_text(rule_row)})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[{"op": "create", "kind": "rule", "id": "index", "data": {"name": "目次"}}],
    )
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert "operations[0].kind" in result.text
    assert "docs/rule/index.yaml" in result.text
    assert "exclude" in result.text
    assert not (worktree / "docs" / "rule" / "index.yaml").exists()


def test_error_when_placement_undecided(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """records を持つ行の paths の先頭が glob のとき、create の配置先を決められず、何も書き込まずに断る（異常系）。"""
    # 準備
    items_row = (
        "  - id: items\n"
        "    paths: [data/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    records: items\n"
    )
    files = sample_file_set(**{"project-index.yaml": sample_config_text(items_row)})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[{"op": "create", "kind": "items", "id": "item-1", "data": {"name": "要素 1"}}],
    )
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert "operations[0].kind" in result.text
    assert "items の新しい文書の配置先を決められません" in result.text
    assert "documents[].paths の先頭を glob を含まない 1 つのファイルにしてください" in result.text
    assert not (worktree / "data").exists()


def test_normal_when_metadata_mapped(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """共通のキー名で書く（正常系）。"""
    # 準備
    decisions_row = (
        "  - id: decisions\n"
        "    paths: [decisions/*.yaml]\n"
        "    schema: schemas/decision.schema.yaml\n"
        "    metadata: {name: title}\n"
    )
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(decisions_row),
            "schemas/decision.schema.yaml": "type: object\nrequired: [id, title]\n",
            "decisions/d1.yaml": "id: d1\ntitle: 決定 1\n",
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "decisions" / "d1.yaml"

    def write(*operations: dict[str, object]) -> ToolResult:
        return env.call(
            "write_docs",
            cwd=str(source.folder),
            worktree=str(worktree),
            operations=list(operations),
        )

    # 実行
    renamed = write(_update("d1", _version(target), set={"name": "新しい名前"}))
    renamed_text = target.read_text(encoding="utf-8")
    created = write({"op": "create", "kind": "decisions", "id": "d2", "data": {"name": "決定 2"}})
    created_text = (worktree / "decisions" / "d2.yaml").read_text(encoding="utf-8")
    by_column = write(_update("d1", _version(target), set={"title": "別の名前"}))
    by_column_text = target.read_text(encoding="utf-8")
    both = write(_update("d1", _version(target), set={"name": "a", "title": "b"}))
    # 検証
    assert dig(renamed.data, "results", 0, "status") == "updated"
    assert "title: 新しい名前" in contents(dig(renamed.data, "results", 0, "diff"))
    assert "name:" not in renamed_text
    assert dig(created.data, "results", 0, "status") == "created"
    assert "title: 決定 2" in created_text
    assert "name:" not in created_text
    assert dig(by_column.data, "results", 0, "status") == "updated"
    assert "title: 別の名前" in by_column_text
    assert both.is_error
    assert "InvalidArgumentError" in both.text
    assert "operations[0].set.name" in both.text
    assert target.read_text(encoding="utf-8") == by_column_text


def test_normal_when_tool_description(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """ツールの説明に、範囲のファイルの作成・削除・改名で管理用の YAML の行を修正することと、`cwd` は指定しても使わず `worktree` でワークツリーを指すことを含める（正常系）。"""
    # 準備
    env = make_server(make_source("sample"))
    # 実行
    response = env.client.post(
        "/mcp/",
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    # 検証
    tools = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
    assert (
        "範囲のファイルを作成・削除・改名したら、管理用の YAML の行を修正する"
        in tools["write_docs"]["description"]
    )
    cwd_descriptions = {
        name: tools[name]["inputSchema"]["properties"]["cwd"]["description"]
        for name in TOOLS_WITH_CWD
    }
    assert cwd_descriptions == dict.fromkeys(TOOLS_WITH_CWD, CWD_DESCRIPTION_TEXT)


def _write_tags(
    env: ServerEnv, source: SourceSpec, worktree: Path, step: YamlObject
) -> tuple[ToolResult, YamlValue]:
    """r1 に update を 1 回当て、結果と書いた後の tags を返す。"""
    target = worktree / "rules" / "r1.yaml"
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("r1", _version(target), **step)],
    )
    return result, load_yaml(target.read_text(encoding="utf-8"))["tags"]


def test_normal_when_tags_are_objects(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """tags[].name の対応を持つ種類で、tags・main_tags への操作をオブジェクトの配列へ書き戻す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(RULES_ROW),
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "rules/r1.yaml": RULE_DOC,
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    # 実行
    first, tags_1 = _write_tags(env, source, worktree, {"add_to": {"tags": ["c"]}})
    second, tags_2 = _write_tags(env, source, worktree, {"remove_from": {"tags": ["b"]}})
    third, tags_3 = _write_tags(env, source, worktree, {"set": {"tags": ["a", "c", "d"]}})
    fourth, tags_4 = _write_tags(env, source, worktree, {"set": {"main_tags": ["c"]}})
    fifth, tags_5 = _write_tags(env, source, worktree, {"set": {"main_tags": ["z"]}})
    sixth, tags_6 = _write_tags(env, source, worktree, {"add_to": {"main_tags": ["d"]}})
    seventh, tags_7 = _write_tags(env, source, worktree, {"remove_from": {"main_tags": ["c"]}})
    eighth, tags_8 = _write_tags(env, source, worktree, {"unset": ["main_tags"]})
    ninth = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            {
                "op": "create",
                "kind": "rules",
                "data": {"id": "r2", "tags": [{"name": "a", "main": True}]},
            }
        ],
    )
    tenth, tags_10 = _write_tags(env, source, worktree, {"set": {"tags": "a"}})
    eleventh, tags_11 = _write_tags(env, source, worktree, {"add_to": {"tags": [{"name": "c"}]}})
    # 検証
    assert not first.is_error
    assert tags_1 == [{"name": "a", "main": True}, {"name": "b"}, {"name": "c"}]
    assert not second.is_error
    assert tags_2 == [{"name": "a", "main": True}, {"name": "c"}]
    assert not third.is_error
    assert tags_3 == [{"name": "a", "main": True}, {"name": "c"}, {"name": "d"}]
    assert not fourth.is_error
    assert tags_4 == [{"name": "a"}, {"name": "c", "main": True}, {"name": "d"}]
    assert fifth.is_error
    assert "InvalidArgumentError" in fifth.text
    assert "z" in fifth.text
    assert tags_5 == [{"name": "a"}, {"name": "c", "main": True}, {"name": "d"}]
    assert not sixth.is_error
    assert tags_6 == [{"name": "a"}, {"name": "c", "main": True}, {"name": "d", "main": True}]
    assert not seventh.is_error
    assert tags_7 == [{"name": "a"}, {"name": "c"}, {"name": "d", "main": True}]
    assert not eighth.is_error
    assert tags_8 == [{"name": "a"}, {"name": "c"}, {"name": "d"}]
    assert ninth.is_error
    assert "InvalidArgumentError" in ninth.text
    assert "operations[0].data.tags" in ninth.text
    assert "名前（文字列）の配列" in ninth.text
    assert not (worktree / "rules" / "r2.yaml").exists()
    assert tenth.is_error
    assert "InvalidArgumentError" in tenth.text
    assert "operations[0].set.tags" in tenth.text
    assert tags_10 == tags_8
    assert eleventh.is_error
    assert "InvalidArgumentError" in eleventh.text
    assert "operations[0].add_to.tags" in eleventh.text
    assert tags_11 == tags_8


# 単一引用符・`: ` を含む二重引用符・引用符なしの値を持つ文書 1
QUOTED_DOC = "id: doc-1\nname: \"A: b\"\ndescription: '2020-12'\nweight: 1\n"


def test_normal_when_quotes_preserved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """書き換えた文書の、変更していない項目の引用符の種類を元のまま書き出す（正常系）。"""
    # 準備
    files = sample_file_set(**{"docs/doc-1.yaml": QUOTED_DOC})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"weight": 2})],
    )
    # 検証
    assert not result.is_error
    assert target.read_text(encoding="utf-8") == (
        "id: doc-1\nname: \"A: b\"\ndescription: '2020-12'\nweight: 2\n"
    )
    assert dig(result.data, "results", 0, "diff") == "- weight: 1\n+ weight: 2"


UNINDENTED_ITEMS_DOC = (
    "id: doc-1\nname: 文書 1\nitems:\n- key: k1\n  label: 名称 1\n- key: k2\n  label: 名称 2\n"
)
INDENTED_ITEMS_DOC = (
    "id: doc-2\nname: 文書 2\nitems:\n  - key: k1\n    label: 名称 1\n"
    "  - key: k2\n    label: 名称 2\n"
)


def test_normal_when_indent_preserved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """書き換えた文書の、変更していない行の字下げを元のまま書き出す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"docs/doc-1.yaml": UNINDENTED_ITEMS_DOC, "docs/doc-2.yaml": INDENTED_ITEMS_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    added = {"items": [{"key": "k3", "label": "名称 3"}]}
    results: dict[str, ToolResult] = {}
    # 実行
    for doc_id in ("doc-1", "doc-2"):
        target = worktree / "docs" / f"{doc_id}.yaml"
        results[doc_id] = env.call(
            "write_docs",
            cwd=str(source.folder),
            worktree=str(worktree),
            operations=[_update(doc_id, _version(target), add_to=added)],
        )
    # 検証
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == (
        UNINDENTED_ITEMS_DOC + "- key: k3\n  label: 名称 3\n"
    )
    assert (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8") == (
        INDENTED_ITEMS_DOC + "  - key: k3\n    label: 名称 3\n"
    )
    assert dig(results["doc-1"].data, "results", 0, "diff") == "+ - key: k3\n+   label: 名称 3"
    assert dig(results["doc-2"].data, "results", 0, "diff") == "+   - key: k3\n+     label: 名称 3"


MARKDOWN_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  description: {type: string}\n"
    "  tags: {type: array, items: {type: string}}\n"
    "  body: {type: string, contentMediaType: text/markdown}\n"
)
# 図の部品を含む値には書き方の警告、embed のマーカーだけの値には知らない印を返す偽の mdmark
FAKE_MDMARK = (
    "import pathlib, sys\n"
    "text = sys.stdin.read()\n"
    "with pathlib.Path(sys.argv[0]).with_name('calls.txt').open('a', encoding='utf-8') as f:\n"
    "    f.write('call\\n')\n"
    "if '<!-- flow -->' in text:\n"
    "    print('-:3: diagram_invalid: 図の定義を読めません')\n"
    "    print('ずれ 1 件')\n"
    "    sys.exit(1)\n"
    "if '<!-- embed: x -->' in text:\n"
    "    print('-:1: unknown_mark: 知らない印 embed です')\n"
    "    print('ずれ 1 件')\n"
    "    sys.exit(1)\n"
    "print('ずれ 0 件')\n"
)
NO_SUMMARY_MDMARK = (
    "import sys\nsys.stdin.read()\nprint('unknown option --text', file=sys.stderr)\nsys.exit(1)\n"
)
FLOW_BODY = '<!-- flow -->\n\n```json\n{"nodes": [\n```\n\n<!-- /flow -->\n'


def _put_mdmark(folder: Path, code: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`code` を本体にした `mdmark` をフォルダに置き、PATH の先頭にそのフォルダを入れる。"""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "mdmark"
    script.write_text(f"#!{sys.executable}\n{code}", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder


def _hide_mdmark(monkeypatch: pytest.MonkeyPatch) -> None:
    """今の PATH から mdmark を持つフォルダを除く（git などのほかのコマンドは引ける状態を保つ）。"""
    folders = os.environ["PATH"].split(os.pathsep)
    kept = [folder for folder in folders if not (Path(folder) / "mdmark").exists()]
    monkeypatch.setenv("PATH", os.pathsep.join(kept))


def _markdown_setup(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> tuple[SourceSpec, ServerEnv, Path]:
    """`body` を Markdown のキーに持つ sample を起動する。"""
    files = sample_file_set(**{"schemas/sample.schema.yaml": MARKDOWN_SCHEMA})
    return _setup(make_source, make_server, add_worktree, files)


def test_normal_when_mdmark_unavailable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mdmark の CLI が無いか点検を終えられないときは、点検せずに書き込み、理由を返す（正常系）。"""
    # 準備
    source, env, worktree = _markdown_setup(make_source, make_server, add_worktree, sample_file_set)
    target = worktree / "docs" / "doc-1.yaml"
    _hide_mdmark(monkeypatch)
    # PATH に無いときに探すサーバーの Python の環境の bin にも mdmark が無いこと
    assert not (Path(sys.executable).parent / "mdmark").exists()
    # 実行（1 回目: PATH に mdmark が無い）
    first = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"body": FLOW_BODY})],
    )
    # 実行（2 回目: 結果を出さずに終わる mdmark）
    _put_mdmark(tmp_path / "bin-no-summary", NO_SUMMARY_MDMARK, monkeypatch)
    second = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"body": FLOW_BODY + "\n2\n"})],
    )
    # 検証
    first_item = dig(first.data, "results", 0)
    second_item = dig(second.data, "results", 0)
    assert not first.is_error
    assert first.data["applied"] is True
    assert dig(first_item, "status") == "updated"
    assert dig(first_item, "unchecked", 0, "path") == "body"
    assert "mdmark の CLI が PATH に見つかりません" in contents(
        dig(first_item, "unchecked", 0, "reason")
    )
    assert not second.is_error
    assert second.data["applied"] is True
    assert dig(second_item, "status") == "updated"
    assert "結果を出さずに終了コード 1" in contents(dig(second_item, "unchecked", 0, "reason"))
    assert "unknown option --text" in contents(dig(second_item, "unchecked", 0, "reason"))
    assert load_yaml(target.read_text(encoding="utf-8"))["body"] == FLOW_BODY + "\n2\n"


def test_error_when_mdmark_warning(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """変えた Markdown のキーの値に mdmark の描画時の書き方の警告があれば何も書かない（異常系）。"""
    # 準備
    bin_dir = _put_mdmark(tmp_path / "bin", FAKE_MDMARK, monkeypatch)
    source, env, worktree = _markdown_setup(make_source, make_server, add_worktree, sample_file_set)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    first_before = first.read_text(encoding="utf-8")
    second_before = second.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-2", _version(second), set={"name": "通る"}),
            _update("doc-1", _version(first), set={"body": FLOW_BODY}),
        ],
    )
    calls_after_error = (bin_dir / "calls.txt").read_text(encoding="utf-8")
    first_after_error = first.read_text(encoding="utf-8")
    second_after_error = second.read_text(encoding="utf-8")
    embed = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(first), set={"body": "<!-- embed: x -->\n"})],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[1].body" in result.text
    assert "mdmark の diagram_invalid（3 行目）" in result.text
    assert "図の定義を読めません" in result.text
    assert first_after_error == first_before
    assert second_after_error == second_before
    assert calls_after_error == "call\n"
    assert not embed.is_error
    assert dig(embed.data, "results", 0, "status") == "updated"
    assert load_yaml(first.read_text(encoding="utf-8"))["body"] == "<!-- embed: x -->\n"


# 値が `止まる` のときは終了せず、ほかの値では 4 秒待って違反なしで終わる偽の mdmark。呼ばれた値を記録する
STOPPING_MDMARK = (
    "import pathlib, sys, time\n"
    "text = sys.stdin.read().strip()\n"
    "with pathlib.Path(sys.argv[0]).with_name('calls.txt').open('a', encoding='utf-8') as f:\n"
    "    f.write(text + '\\n')\n"
    "time.sleep(600 if text == '止まる' else 4)\n"
    "print('ずれ 0 件')\n"
)


def test_normal_when_parallel_mdmark_times_out(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """制限時間を超えた値と、その後に起動していない値は点検できなかったキーにし、並べて起動していた値は点検の結果を使用する（正常系）。"""
    # 準備
    bin_dir = _put_mdmark(tmp_path / "bin", STOPPING_MDMARK, monkeypatch)
    source = make_source(
        "sample", sample_file_set(**{"schemas/sample.schema.yaml": MARKDOWN_SCHEMA})
    )
    worktree = add_worktree(source.folder, "x")
    env = make_server(source, settings_extra="timeouts: {script_sec: 6}\n")
    bodies = ["止まる", "値 1", "値 2", "値 3", "値 4", "値 5", "値 6", "値 7"]
    # 実行（決定値 4 の 2 倍の件数）
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            {
                "op": "create",
                "kind": "sample",
                "data": {"id": f"new-{index}", "name": f"新規 {index}", "body": body},
            }
            for index, body in enumerate(bodies)
        ],
    )
    # 検証
    results = objects(result.data["results"])
    unchecked = {
        contents(item["id"]): item["unchecked"] for item in results if item.get("unchecked")
    }
    calls = (bin_dir / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert not result.is_error
    assert result.data["applied"] is True
    assert [item["id"] for item in results] == [
        "new-0",
        "new-1",
        "new-2",
        "new-3",
        "new-4",
        "new-5",
        "new-6",
        "new-7",
    ]
    assert [item["status"] for item in results] == ["created"] * 8
    assert list(unchecked) == ["new-0", "new-7"]
    assert dig(unchecked["new-0"], 0, "path") == "body"
    assert "timeouts.script_sec" in contents(dig(unchecked["new-0"], 0, "reason"))
    assert unchecked["new-7"] == unchecked["new-0"]
    assert sorted(calls) == ["値 1", "値 2", "値 3", "値 4", "値 5", "値 6", "止まる"]


def test_normal_when_relative_ref_in_defs(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """$defs の中の相対パスの参照を解決して検査し、部分更新を書き込む（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": DEFS_REF_SCHEMA,
            "schemas/common.schema.yaml": COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1", "文書 1", description="1 件目", entries=ENTRIES
            ),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update(
                "doc-1",
                _version(target),
                text_edits=[{"field": "description", "old": "1 件目", "new": "一件目"}],
            )
        ],
    )
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert dig(result.data, "results", 0, "status") == "updated"
    assert load_yaml(target.read_text(encoding="utf-8"))["description"] == "一件目"


def test_normal_when_ref_has_sibling_keywords(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """種類のスキーマの `$ref` の参照先と、`$ref` と同じ階層のキーの両方を満たす文書を書き込む（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": SIBLING_REF_SCHEMA,
            "schemas/common.schema.yaml": SIBLING_COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1",
                "文書 1",
                type="effect",
                uses=[{"name": "b", "body": "そのまま"}, {"name": "a", "body": "書き出す"}],
            ),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-1", _version(target), text_edits=[_edit("#uses[a].body")]),
            {
                "op": "create",
                "kind": "sample",
                "id": "doc-9",
                "data": {"name": "文書 9", "type": "effect"},
            },
        ],
    )
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert [dig(item, "status") for item in as_yaml_list(dig(result.data, "results"))] == [
        "updated",
        "created",
    ]
    assert load_yaml(target.read_text(encoding="utf-8"))["uses"] == [
        {"name": "b", "body": "そのまま"},
        {"name": "a", "body": "保存する"},
    ]
    assert load_yaml((worktree / "docs" / "doc-9.yaml").read_text(encoding="utf-8")) == {
        "name": "文書 9",
        "type": "effect",
        "id": "doc-9",
    }


def test_error_when_ref_sibling_keyword_violated(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """参照先を満たし、`$ref` と同じ階層のキーを満たさない文書を拒否する（異常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": SIBLING_REF_SCHEMA,
            "schemas/common.schema.yaml": SIBLING_COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1",
                "文書 1",
                type="effect",
                uses=[{"name": "b", "body": "そのまま"}, {"name": "a", "body": "書き出す"}],
            ),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"type": "other"})],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0].type" in result.text
    assert "'effect' was expected" in result.text
    assert "検査に通らない操作があります: 1 件" in result.text
    assert target.read_text(encoding="utf-8") == before


def test_normal_when_cyclic_ref_in_other_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """別のファイルの中で循環する参照をそのファイルの定義を指したまま検査し、部分更新を書き込む（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": TREE_REF_SCHEMA,
            "schemas/common.schema.yaml": TREE_COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", description="1 件目", tree=TREE),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update(
                "doc-1",
                _version(target),
                text_edits=[{"field": "description", "old": "1 件目", "new": "一件目"}],
            )
        ],
    )
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert dig(result.data, "results", 0, "status") == "updated"
    assert load_yaml(target.read_text(encoding="utf-8"))["description"] == "一件目"


def test_error_when_schema_ref_unresolvable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """スキーマの参照を解決できないときは、解決できなかった参照を違反として返し、何も書かない（異常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": MISSING_REF_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1", "文書 1", description="1 件目", entries=ENTRIES
            ),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update(
                "doc-1",
                _version(target),
                text_edits=[{"field": "description", "old": "1 件目", "new": "一件目"}],
            )
        ],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0]" in result.text
    assert MISSING_REF in result.text
    assert "schemas/sample.schema.yaml" in result.text
    assert target.read_text(encoding="utf-8") == before


def _slow_validator_files(
    sample_file_set: Callable[..., dict[str, str]], wait_sec: int
) -> dict[str, str]:
    """`wait_sec` 秒待ってから違反なしで終わる検査のスクリプト `slow` を持つ配信元のファイル一式。"""
    config = (
        "name: sample\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: sample\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    validators: [slow]\n"
        "validators:\n"
        "  - id: slow\n"
        "    run: [python3, scripts/slow.py]\n"
    )
    script = f"import sys, time\nsys.stdin.read()\ntime.sleep({wait_sec})\nprint('[]')\n"
    return sample_file_set(**{"project-index.yaml": config, "scripts/slow.py": script})


def test_error_when_write_deadline_exceeded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """検査が書き込みの期限までに終了しなければ、検査のスクリプトを止めて、何も書き込まずに時間切れを返却する（異常系）。"""
    # 準備
    source = make_source("sample", _slow_validator_files(sample_file_set, 4))
    worktree = add_worktree(source.folder, "x")
    env = make_server(source, settings_extra="timeouts: {docs_mcp_write_deadline_sec: 2}\n")
    target = worktree / "docs" / "doc-1.yaml"
    before_text = target.read_text(encoding="utf-8")
    before = _version(target)
    # 実行
    started = time.monotonic()
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", before, set={"name": "新しい名前"})],
    )
    elapsed = time.monotonic() - started
    time.sleep(4)
    searched = env.call(
        "search_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        filter={"field": "id", "op": "eq", "values": ["doc-1"]},
        format="json",
    )
    # 検証
    assert result.is_error is True
    assert result.text.startswith(
        "WriteDeadlineExceededError: 書き込みの期限"
        "（2 秒・設定のキー timeouts.docs_mcp_write_deadline_sec）を超えたため"
    )
    assert "ファイルを書き換えずに止めました" in result.text
    assert elapsed < 3
    assert target.read_text(encoding="utf-8") == before_text
    assert dig(searched.data, "items", 0, "values", "version") == before


def test_error_when_validator_timed_out(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """`validators[]` のスクリプトが `timeouts.script_sec` を超えたら止め、止めたスクリプトの ID を違反として返却する（異常系）。"""
    # 準備
    source = make_source("sample", _slow_validator_files(sample_file_set, 5))
    worktree = add_worktree(source.folder, "x")
    env = make_server(source, settings_extra="timeouts: {script_sec: 1}\n")
    target = worktree / "docs" / "doc-1.yaml"
    before_text = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"name": "新しい名前"})],
    )
    # 検証
    assert result.is_error is True
    assert result.text.startswith("ValidationFailedError:")
    assert not result.text.startswith("Error executing tool")
    assert (
        "slow: 検査を実行できませんでした（制限時間（1 秒・設定のキー timeouts.script_sec）を超えたため、スクリプトを止めました。）"
        in result.text
    )
    assert target.read_text(encoding="utf-8") == before_text


def _batch_validator_files(
    sample_file_set: Callable[..., dict[str, str]],
    scripts: dict[str, str],
    *,
    batch_id: str = "batch",
) -> dict[str, str]:
    """文書 3 件（doc-1〜doc-3）と、`scripts` の ID の検査のスクリプトを持つ配信元のファイル一式。

    ID が `batch_id` の行は `input: documents` にし、それ以外の行は `input` を省く。
    """
    rows = "".join(
        f"  - id: {validator_id}\n    run: [python3, scripts/{validator_id}.py]\n"
        + ("    input: documents\n" if validator_id == batch_id else "")
        for validator_id in scripts
    )
    config = (
        "name: sample\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: sample\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        f"    validators: [{', '.join(scripts)}]\n"
        "validators:\n"
        f"{rows}"
    )
    script_files = {
        f"scripts/{validator_id}.py": script for validator_id, script in scripts.items()
    }
    return sample_file_set(
        **{"project-index.yaml": config, "docs/doc-3.yaml": "id: doc-3\nname: 文書 3\n"},
        **script_files,
    )


def _counting_script(counter: Path, line: str) -> str:
    """起動するたびに `counter` へ式 `line` の値を 1 行追記し、違反なしで終わる検査のスクリプト。"""
    return (
        "import json, sys\n"
        "stdin = sys.stdin.read()\n"
        f"with open({str(counter)!r}, 'a', encoding='utf-8') as file:\n"
        f"    file.write(str({line}) + '\\n')\n"
        "print('[]')\n"
    )


# 標準入力の配列のうち、`name: NG` を持つ要素ごとに `index` つきの違反を出す検査のスクリプト
NG_BATCH_SCRIPT = (
    "import json, sys\n"
    "items = json.loads(sys.stdin.read())\n"
    "print(json.dumps([\n"
    "    {'index': index, 'path': 'name', 'rule': 'NG は使用できない'}\n"
    "    for index, item in enumerate(items)\n"
    "    if 'name: NG' in item['body'].splitlines()\n"
    "]))\n"
)


def test_normal_when_batch_validator(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """`input: documents` の `validators[]` の行を、1 回の呼び出しで検査する全ての文書をまとめて 1 回だけ起動し、`input` を省いた行は今と同じく文書ごとに起動する（正常系）。"""
    # 準備
    batch_log = tmp_path / "batch.log"
    single_log = tmp_path / "single.log"
    scripts = {
        # 標準入力の配列の要素の数を追記する
        "batch": _counting_script(batch_log, "len(json.loads(stdin))"),
        # 起動した回数だけ `run` を追記する
        "single": _counting_script(single_log, "'run'"),
    }
    files = _batch_validator_files(sample_file_set, scripts)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    third = worktree / "docs" / "doc-3.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-1", _version(first), set={"name": "新しい名前 1"}),
            _update("doc-2", _version(second), set={"name": "新しい名前 2"}),
            _update("doc-3", _version(third), set={"name": "新しい名前 3"}),
        ],
    )
    # 検証
    results = as_yaml_list(result.data["results"])
    assert not result.is_error
    assert result.data["applied"] is True
    assert [dig(item, "status") for item in results] == ["updated", "updated", "updated"]
    assert batch_log.read_text(encoding="utf-8") == "3\n"
    assert single_log.read_text(encoding="utf-8") == "run\nrun\nrun\n"
    assert load_yaml(first.read_text(encoding="utf-8"))["name"] == "新しい名前 1"
    assert load_yaml(second.read_text(encoding="utf-8"))["name"] == "新しい名前 2"
    assert load_yaml(third.read_text(encoding="utf-8"))["name"] == "新しい名前 3"


def test_error_when_batch_validator_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """`input: documents` の行の違反を、`index` が指す文書の操作の添字に振り分ける（異常系）。"""
    # 準備
    files = _batch_validator_files(sample_file_set, {"batch": NG_BATCH_SCRIPT})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    third = worktree / "docs" / "doc-3.yaml"
    first_before = first.read_text(encoding="utf-8")
    second_before = second.read_text(encoding="utf-8")
    third_before = third.read_text(encoding="utf-8")
    operations = [
        _update("doc-1", _version(first), set={"name": "新しい名前 1"}),
        _update("doc-2", _version(second), set={"name": "NG"}),
        _update("doc-3", _version(third), set={"name": "新しい名前 3"}),
    ]
    # 実行
    atomic = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=operations
    )
    first_after_atomic = first.read_text(encoding="utf-8")
    second_after_atomic = second.read_text(encoding="utf-8")
    third_after_atomic = third.read_text(encoding="utf-8")
    not_atomic = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=operations,
        atomic=False,
    )
    # 検証
    assert atomic.is_error is True
    assert atomic.text.startswith("ValidationFailedError:")
    assert "operations[1]" in atomic.text
    assert "operations[0]" not in atomic.text
    assert "operations[2]" not in atomic.text
    assert atomic.text.count("batch: NG は使用できない") == 1
    assert first_after_atomic == first_before
    assert second_after_atomic == second_before
    assert third_after_atomic == third_before
    results = as_yaml_list(not_atomic.data["results"])
    assert not not_atomic.is_error
    assert [dig(item, "status") for item in results] == ["updated", "failed", "updated"]
    assert len(as_yaml_list(dig(results, 1, "errors"))) == 1
    assert dig(results, 1, "errors", 0, "path") == "operations[1].name"
    assert dig(results, 1, "errors", 0, "rule") == "batch: NG は使用できない"
    assert load_yaml(first.read_text(encoding="utf-8"))["name"] == "新しい名前 1"
    assert second.read_text(encoding="utf-8") == second_before
    assert load_yaml(third.read_text(encoding="utf-8"))["name"] == "新しい名前 3"


def _single_validator_files(
    sample_file_set: Callable[..., dict[str, str]], script: str
) -> dict[str, str]:
    """`input` を省いた検査のスクリプト `single` を持つ配信元のファイル一式。"""
    return _batch_validator_files(sample_file_set, {"single": script})


def _recording_script(folder: Path, wait_sec: int) -> str:
    """起動と終了の時刻を、`folder` の文書ごとのファイルに記録する検査のスクリプト。間に `wait_sec` 秒待つ。"""
    return (
        "import pathlib, sys, time\n"
        "doc_id = sys.stdin.read().splitlines()[0].removeprefix('id: ')\n"
        f"log = pathlib.Path({str(folder)!r}) / doc_id\n"
        "with log.open('a', encoding='utf-8') as file:\n"
        "    file.write(f'start {time.monotonic()}\\n')\n"
        f"time.sleep({wait_sec})\n"
        "with log.open('a', encoding='utf-8') as file:\n"
        "    file.write(f'end {time.monotonic()}\\n')\n"
        "print('[]')\n"
    )


def _recorded_events(folder: Path) -> dict[str, list[tuple[str, float]]]:
    """`_recording_script` の記録を、文書の ID ごとに（起動か終了・時刻）の並びで返却する。"""
    return {
        file.name: [
            (kind, float(moment))
            for kind, moment in (
                line.split() for line in file.read_text(encoding="utf-8").splitlines()
            )
        ]
        for file in sorted(folder.iterdir())
    }


def _max_running(events: dict[str, list[tuple[str, float]]]) -> int:
    """起動から終了までの区間が、同時に重なっていた数の最大を返却する。"""
    ordered = sorted((event for row in events.values() for event in row), key=lambda row: row[1])
    return max(accumulate(1 if kind == "start" else -1 for kind, _ in ordered))


def _create_notes(count: int) -> list[dict[str, object]]:
    """`new-0` からの `count` 件の文書を作成する `create` の操作を並べる。"""
    return [
        {
            "op": "create",
            "kind": "sample",
            "data": {"id": f"new-{index}", "name": f"新規 {index}"},
        }
        for index in range(count)
    ]


def test_normal_when_validators_run_in_parallel(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """`input` を省いた行を、複数の文書について並べて起動し、同時に実行する数を決定値までに抑える（正常系）。"""
    # 準備
    records = tmp_path / "records"
    records.mkdir()
    files = _single_validator_files(sample_file_set, _recording_script(records, 1))
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    # 実行（決定値 4 の 2 倍の件数）
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=_create_notes(8),
    )
    # 検証
    results = as_yaml_list(result.data["results"])
    events = _recorded_events(records)
    ids = ["new-0", "new-1", "new-2", "new-3", "new-4", "new-5", "new-6", "new-7"]
    assert not result.is_error
    assert result.data["applied"] is True
    assert [dig(item, "id") for item in results] == ids
    assert [dig(item, "status") for item in results] == ["created"] * 8
    assert 2 <= _max_running(events) <= 4
    assert list(events) == ids
    assert [[kind for kind, _ in row] for row in events.values()] == [["start", "end"]] * 8


# `name` が `遅い NG` の文書は 1 秒待ってから、`速い NG` の文書は待たずに違反を出す検査のスクリプト
SLOW_AND_FAST_NG_SCRIPT = (
    "import json, sys, time\n"
    "lines = sys.stdin.read().splitlines()\n"
    "if 'name: 遅い NG' in lines:\n"
    "    time.sleep(1)\n"
    "    print(json.dumps([{'path': 'name', 'rule': '遅い違反'}]))\n"
    "elif 'name: 速い NG' in lines:\n"
    "    print(json.dumps([{'path': 'name', 'rule': '速い違反'}]))\n"
    "else:\n"
    "    print('[]')\n"
)


def test_error_when_parallel_validators_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """並べて起動した検査の違反を、終了の順によらず操作の添字の順に返却する（異常系）。"""
    # 準備
    files = _single_validator_files(sample_file_set, SLOW_AND_FAST_NG_SCRIPT)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    third = worktree / "docs" / "doc-3.yaml"
    first_before = first.read_text(encoding="utf-8")
    second_before = second.read_text(encoding="utf-8")
    third_before = third.read_text(encoding="utf-8")
    operations = [
        _update("doc-1", _version(first), set={"name": "遅い NG"}),
        _update("doc-2", _version(second), set={"name": "速い NG"}),
        _update("doc-3", _version(third), set={"name": "新しい名前 3"}),
    ]
    # 実行
    atomic = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=operations
    )
    first_after_atomic = first.read_text(encoding="utf-8")
    second_after_atomic = second.read_text(encoding="utf-8")
    third_after_atomic = third.read_text(encoding="utf-8")
    not_atomic = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=operations,
        atomic=False,
    )
    # 検証
    assert atomic.is_error is True
    assert atomic.text.startswith("ValidationFailedError:")
    assert re.findall(r"operations\[\d+\]", atomic.text) == ["operations[0]", "operations[1]"]
    assert re.findall(r"single: \S+違反", atomic.text) == ["single: 遅い違反", "single: 速い違反"]
    assert first_after_atomic == first_before
    assert second_after_atomic == second_before
    assert third_after_atomic == third_before
    results = as_yaml_list(not_atomic.data["results"])
    assert not not_atomic.is_error
    assert not_atomic.data["applied"] is True
    assert [dig(item, "status") for item in results] == ["failed", "failed", "updated"]
    assert first.read_text(encoding="utf-8") == first_before
    assert second.read_text(encoding="utf-8") == second_before
    assert load_yaml(third.read_text(encoding="utf-8"))["name"] == "新しい名前 3"


# `description` が `NG` の文書に違反を 1 件出す検査のスクリプト（見本の文書は値を引用符で囲む）
NG_DESCRIPTION_SCRIPT = (
    "import json, sys\n"
    "failed = 'description: \"NG\"' in sys.stdin.read().splitlines()\n"
    "found = [{'path': 'description', 'rule': 'NG は使用できない'}] if failed else []\n"
    "print(json.dumps(found))\n"
)


def test_error_when_earlier_operation_on_same_document_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """後の操作で最後の内容が合格しても、先の操作の違反をその添字で返却し、後の操作は先の操作を取り消した状態に適用する（異常系）。"""
    # 準備
    files = _single_validator_files(sample_file_set, NG_DESCRIPTION_SCRIPT)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    name = {"name": value_hash("文書 1")}
    description = {"description": value_hash("1 件目")}
    operations = [
        _update("doc-1", description, set={"description": "NG"}),
        _update("doc-1", name, set={"name": "新しい名前"}),
        _update("doc-1", description, set={"description": "新しい説明"}),
    ]
    # 実行
    atomic = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=operations
    )
    after_atomic = target.read_text(encoding="utf-8")
    not_atomic = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=operations,
        atomic=False,
    )
    # 検証
    assert atomic.is_error is True
    assert atomic.text.startswith("ValidationFailedError:")
    assert re.findall(r"operations\[\d+\]", atomic.text) == ["operations[0]"]
    assert atomic.text.count("single: NG は使用できない") == 1
    assert after_atomic == before
    results = as_yaml_list(not_atomic.data["results"])
    written = load_yaml(target.read_text(encoding="utf-8"))
    assert not not_atomic.is_error
    assert [dig(item, "status") for item in results] == ["failed", "updated", "updated"]
    assert written["name"] == "新しい名前"
    assert written["description"] == "新しい説明"


def test_error_when_parallel_validators_exceed_deadline(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """期限を過ぎたら、実行中の全てのスクリプトを止め、残りを起動せずに時間切れを返却する（異常系）。"""
    # 準備
    records = tmp_path / "records"
    records.mkdir()
    source = make_source(
        "sample", _single_validator_files(sample_file_set, _recording_script(records, 10))
    )
    worktree = add_worktree(source.folder, "x")
    env = make_server(source, settings_extra="timeouts: {docs_mcp_write_deadline_sec: 3}\n")
    # 実行（決定値 4 の 2 倍の件数）
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=_create_notes(8),
    )
    # 止まらなかったスクリプトがあれば、終了を記録する時間まで待つ
    time.sleep(10)
    # 検証
    events = _recorded_events(records)
    assert result.is_error is True
    assert result.text.startswith(
        "WriteDeadlineExceededError: 書き込みの期限"
        "（3 秒・設定のキー timeouts.docs_mcp_write_deadline_sec）を超えたため"
    )
    assert 1 <= len(events) <= 4
    assert {tuple(kind for kind, _ in row) for row in events.values()} == {("start",)}
    assert sorted(file.name for file in (worktree / "docs").iterdir()) == [
        "doc-1.yaml",
        "doc-2.yaml",
        "doc-3.yaml",
    ]


NOTES_ROW = (
    "  - id: notes\n"
    "    paths: [notes/index.yaml]\n"
    "    schema: schemas/notes.schema.yaml\n"
    "    records: items\n"
    "    body_file: path\n"
)
NOTES_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  items:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        id: {type: string}\n"
    "        path: {type: string}\n"
)
NOTES = "items:\n  - id: n1\n    path: n1.md\n"
NOTE_1 = "# n1\n古い行\n"


def _notes_files(
    sample_file_set: Callable[..., dict[str, str]], sample_config_text: Callable[..., str]
) -> dict[str, str]:
    """本文のファイルを持つ行 `notes` と、sample の文書を持つ配信元のファイル一式を返す。"""
    return sample_file_set(
        **{
            "project-index.yaml": sample_config_text(NOTES_ROW),
            "schemas/notes.schema.yaml": NOTES_SCHEMA,
            "notes/index.yaml": NOTES,
            "notes/n1.md": NOTE_1,
        }
    )


def test_normal_when_body_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`records`・`body_file` の行で、要素と本文のファイルを作成・一部の置き換え・全体の置き換えをする（正常系）。"""
    # 準備
    files = _notes_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    n1_version = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])
    edit = _update(
        "n1", n1_version, text_edits=[{"field": "@body", "old": "古い行", "new": "新しい行"}]
    )
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    created = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n2", "path": "n2.md", "@body": "本文\n"},
            }
        ],
    )
    created_text = (worktree / "notes" / "n2.md").read_text(encoding="utf-8")
    tried = env.call("write_docs", **common, operations=[edit], dry_run=True)
    tried_text = (worktree / "notes" / "n1.md").read_text(encoding="utf-8")
    edited = env.call("write_docs", **common, operations=[edit])
    searched = env.call(
        "search_docs",
        **common,
        filter={"field": "id", "op": "eq", "values": ["n1"]},
        format="json",
    )
    stale = env.call("write_docs", **common, operations=[edit])
    replaced = env.call(
        "write_docs",
        **common,
        operations=[
            _update(
                "n2",
                str(dig(created.data, "results", 0, "version")),
                set={"@body": "置き換えた本文\n"},
            )
        ],
    )
    # 検証
    index = load_yaml((worktree / "notes" / "index.yaml").read_text(encoding="utf-8"))
    assert not created.is_error
    assert index["items"] == [{"id": "n1", "path": "n1.md"}, {"id": "n2", "path": "n2.md"}]
    assert created_text == "本文\n"
    assert tried.data["applied"] is False
    assert "@@ notes/n1.md" in contents(dig(tried.data, "results", 0, "diff"))
    assert "新しい行" in contents(dig(tried.data, "results", 0, "diff"))
    assert tried_text == NOTE_1
    assert not edited.is_error
    assert str(dig(edited.data, "results", 0, "version")) != n1_version
    assert dig(searched.data, "items", 0, "values", "version") == dig(
        edited.data, "results", 0, "version"
    )
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == "# n1\n新しい行\n"
    assert stale.is_error
    assert "VersionMismatchError" in stale.text
    assert not replaced.is_error
    assert (worktree / "notes" / "n2.md").read_text(encoding="utf-8") == "置き換えた本文\n"


ABSENT_NOTES = "items:\n  - id: n1\n    path: n1.md\n  - id: n3\n  - id: n5\n"


def _absent_files(
    sample_file_set: Callable[..., dict[str, str]], sample_config_text: Callable[..., str]
) -> dict[str, str]:
    """本文のファイルを持つ n1 と、持たない n3・n5 の行 `notes` と、n5 を指す文書 1 を持つ配信元のファイル一式を返す。"""
    return {
        **_notes_files(sample_file_set, sample_config_text),
        "notes/index.yaml": ABSENT_NOTES,
        "docs/doc-1.yaml": (
            "id: doc-1\nname: 文書 1\nrelated:\n  - to: n5\n    type: references\n"
        ),
    }


def _note_files(worktree: Path) -> list[str]:
    """ワークツリーの `notes/` のファイル名を並べて返す。"""
    return sorted(path.name for path in (worktree / "notes").iterdir())


def test_normal_when_body_file_absent(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`body_file` の列を持たない要素を作成・更新・改名し、後から本文のファイルを付ける（正常系）。"""
    # 準備
    files = _absent_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    before = _note_files(worktree)
    # 実行
    created = env.call(
        "write_docs", **common, operations=[{"op": "create", "kind": "notes", "data": {"id": "n4"}}]
    )
    after_create = (
        _note_files(worktree),
        (worktree / "notes" / "index.yaml").read_text(encoding="utf-8"),
    )
    titled = env.call(
        "write_docs",
        **common,
        operations=[_update("n3", value_hash({"id": "n3"}), set={"title": "t"})],
    )
    after_title = (
        _note_files(worktree),
        (worktree / "notes" / "index.yaml").read_text(encoding="utf-8"),
    )
    bodied = env.call(
        "write_docs",
        **common,
        operations=[
            _update(
                "n3",
                str(dig(titled.data, "results", 0, "version")),
                set={"path": "n3.md", "@body": "本文\n"},
            )
        ],
    )
    after_body = _note_files(worktree)
    renamed = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "rename",
                "id": "n5",
                "expected_version": value_hash({"id": "n5"}),
                "new_id": "n9",
            }
        ],
    )
    # 検証
    assert not created.is_error
    assert str(dig(created.data, "results", 0, "id")) == "n4"
    assert after_create[0] == before
    assert dig(load_yaml(after_create[1]), "items", -1) == {"id": "n4"}
    assert not titled.is_error
    assert after_title[0] == before
    assert dig(load_yaml(after_title[1]), "items", 1) == {"id": "n3", "title": "t"}
    assert not bodied.is_error
    assert "@@ notes/n3.md" in contents(dig(bodied.data, "results", 0, "diff"))
    assert (worktree / "notes" / "n3.md").read_text(encoding="utf-8") == "本文\n"
    assert not renamed.is_error
    index = load_yaml((worktree / "notes" / "index.yaml").read_text(encoding="utf-8"))
    assert index["items"] == [
        {"id": "n1", "path": "n1.md"},
        {"id": "n3", "title": "t", "path": "n3.md"},
        {"id": "n9"},
        {"id": "n4"},
    ]
    doc_1 = load_yaml((worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8"))
    assert doc_1["related"] == [{"to": "n9", "type": "references"}]
    assert _note_files(worktree) == after_body


def test_error_when_body_without_body_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """本文のファイルの有無を片方だけで切り替える操作と、本文のファイルを持たない要素への `new_path` を断る（異常系）。"""
    # 準備
    files = _absent_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    n3 = value_hash({"id": "n3"})
    n1 = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])
    operations = [
        {"op": "create", "kind": "notes", "data": {"id": "n6", "@body": "本文\n"}},
        _update("n3", n3, set={"@body": "本文\n"}),
        _update("n3", n3, set={"path": "n3.md"}),
        _update("n3", n3, text_edits=[{"field": "@body", "old": "a", "new": "b"}]),
        {"op": "rename", "id": "n3", "expected_version": n3, "new_path": "notes/n7.md"},
        _update("n1", n1, unset=["path"]),
        {"op": "replace", "id": "n1", "expected_version": n1, "data": {"id": "n1"}},
    ]
    # 実行
    results = [env.call("write_docs", **common, operations=[operation]) for operation in operations]
    # 検証
    assert [result.is_error for result in results] == [True] * 7
    assert ["InvalidArgumentError" in result.text for result in results] == [True] * 7
    assert [
        path in result.text
        for path, result in zip(
            [
                "operations[0].data.path",
                "operations[0].set.path",
                "operations[0].set.@body",
                "operations[0].text_edits[0].field",
                "operations[0].new_path",
                "operations[0].unset.path",
                "operations[0].data.path",
            ],
            results,
            strict=True,
        )
    ] == [True] * 7
    assert (worktree / "notes" / "index.yaml").read_text(encoding="utf-8") == ABSENT_NOTES
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == NOTE_1
    assert _note_files(worktree) == ["index.yaml", "n1.md"]


def test_error_when_body_file_outside_source(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """配信元の外へ解かれる本文のファイルのパスの `create` を断り、何も書かない（異常系）。"""
    # 準備
    files = _notes_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    n4 = {"op": "create", "kind": "notes", "data": {"id": "n4", "path": "n4.md", "@body": "本文\n"}}
    # 実行
    outside = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n3", "path": "../../outside/n3.md", "@body": "本文\n"},
            },
            n4,
        ],
    )
    existing = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n3", "path": "n1.md", "@body": "本文\n"},
            }
        ],
    )
    # 検証
    assert outside.is_error
    assert "ValidationFailedError" in outside.text
    assert "operations[0].path" in outside.text
    assert existing.is_error
    assert "operations[0].path" in existing.text
    assert (worktree / "notes" / "index.yaml").read_text(encoding="utf-8") == NOTES
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == NOTE_1
    assert not (worktree / "notes" / "n4.md").exists()
    assert not (worktree.parent / "outside").exists()


def test_error_when_body_not_accepted(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`@body` を受けられない操作と、`body_file` の列の値を変える操作を断る（異常系）。"""
    # 準備
    files = _notes_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    doc_1 = worktree / "docs" / "doc-1.yaml"
    doc_1_before = doc_1.read_text(encoding="utf-8")
    n1_version = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])
    # 実行
    no_body_file = env.call(
        "write_docs", **common, operations=[_update("doc-1", _version(doc_1), set={"@body": "x"})]
    )
    without_body = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "notes", "data": {"id": "n2", "path": "n2.md"}}],
    )
    moved = env.call(
        "write_docs", **common, operations=[_update("n1", n1_version, set={"path": "other.md"})]
    )
    # 検証
    assert no_body_file.is_error
    assert "InvalidArgumentError" in no_body_file.text
    assert "operations[0].set.@body" in no_body_file.text
    assert without_body.is_error
    assert "operations[0].data.@body" in without_body.text
    assert moved.is_error
    assert "operations[0].set.path" in moved.text
    assert doc_1.read_text(encoding="utf-8") == doc_1_before
    assert (worktree / "notes" / "index.yaml").read_text(encoding="utf-8") == NOTES
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == NOTE_1


EXISTING_BODIES = {"notes/n6.md": "# n6\n", "notes/n7.md": "# n7\n", "notes/n8.md": "# n8\n"}


def test_normal_when_existing_body_file_adopted(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`@body` を渡さず既にあるファイルを指す `create`・`update`・`replace` が、そのファイルを本文のファイルにする（正常系）。"""
    # 準備
    files = {**_absent_files(sample_file_set, sample_config_text), **EXISTING_BODIES}
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    created = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "notes", "data": {"id": "n6", "path": "n6.md"}}],
    )
    searched = env.call(
        "search_docs",
        **common,
        filter={"field": "id", "op": "eq", "values": ["n6"]},
        view="full",
        format="json",
    )
    updated = env.call(
        "write_docs",
        **common,
        operations=[_update("n3", value_hash({"id": "n3"}), set={"path": "n7.md"})],
    )
    replaced = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "replace",
                "id": "n5",
                "expected_version": value_hash({"id": "n5"}),
                "data": {"id": "n5", "path": "n8.md"},
            }
        ],
    )
    # 検証
    index = load_yaml((worktree / "notes" / "index.yaml").read_text(encoding="utf-8"))
    assert not created.is_error
    assert not updated.is_error
    assert not replaced.is_error
    assert index["items"] == [
        {"id": "n1", "path": "n1.md"},
        {"id": "n3", "path": "n7.md"},
        {"id": "n5", "path": "n8.md"},
        {"id": "n6", "path": "n6.md"},
    ]
    assert (worktree / "notes" / "n6.md").read_text(encoding="utf-8") == "# n6\n"
    assert (worktree / "notes" / "n7.md").read_text(encoding="utf-8") == "# n7\n"
    assert (worktree / "notes" / "n8.md").read_text(encoding="utf-8") == "# n8\n"
    assert "# n6" in searched.text
    assert "@@" not in contents(dig(created.data, "results", 0, "diff"))
    assert "@@" not in contents(dig(updated.data, "results", 0, "diff"))
    assert "@@" not in contents(dig(replaced.data, "results", 0, "diff"))
    assert str(dig(created.data, "results", 0, "version")) == value_hash(
        [{"id": "n6", "path": "n6.md"}, "# n6\n"]
    )
    assert dig(searched.data, "items", 0, "values", "version") == dig(
        created.data, "results", 0, "version"
    )


DRAFTS_ROW = (
    "  - id: drafts\n"
    "    paths: [drafts/*.yaml]\n"
    "    exclude: [drafts/skip.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
)
GENERATORS = "generators:\n  - id: generate\n    run: [python3, scripts/generate.py]\n"
GENERATE_SCRIPT = "print('generate')\n"
SKIPPED_DRAFT = "id: skip\nname: 除外\n"


def test_error_when_existing_body_file_not_adoptable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """配信元のいずれかの文書のファイルか配信元の文書でないファイルを指す操作と、`@body` を渡して既にあるファイルを指す `create` を断り、直し方に取れる方法を示す（異常系）。"""
    # 準備
    files = {
        **_notes_files(sample_file_set, sample_config_text),
        # どの行も指さない生成の行と、`exclude[]` を持つ行 `drafts` を加えた配信元の設定
        "project-index.yaml": sample_config_text(NOTES_ROW + DRAFTS_ROW + GENERATORS),
        "notes/n6.md": "# n6\n",
        "scripts/generate.py": GENERATE_SCRIPT,
        "drafts/skip.yaml": SKIPPED_DRAFT,
    }
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    doc_1_before = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    config_before = (worktree / "project-index.yaml").read_text(encoding="utf-8")
    schema_before = (worktree / "schemas" / "notes.schema.yaml").read_text(encoding="utf-8")
    # 実行
    other_body = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "notes", "data": {"id": "n10", "path": "n1.md"}}],
    )
    records_index = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "notes", "data": {"id": "n11", "path": "index.yaml"}}],
    )
    document_file = env.call(
        "write_docs",
        **common,
        operations=[
            {"op": "create", "kind": "notes", "data": {"id": "n12", "path": "../docs/doc-1.yaml"}}
        ],
    )
    with_body = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n13", "path": "n6.md", "@body": "本文\n"},
            }
        ],
    )
    config_file = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n14", "path": "../project-index.yaml"},
            }
        ],
    )
    script_file = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n15", "path": "../scripts/generate.py"},
            }
        ],
    )
    excluded_file = env.call(
        "write_docs",
        **common,
        operations=[
            {"op": "create", "kind": "notes", "data": {"id": "n16", "path": "../drafts/skip.yaml"}}
        ],
    )
    schema_file = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "create",
                "kind": "notes",
                "data": {"id": "n17", "path": "../schemas/notes.schema.yaml"},
            }
        ],
    )
    # 検証
    assert other_body.is_error
    assert "ValidationFailedError" in other_body.text
    assert "operations[0].path" in other_body.text
    assert "n1" in other_body.text
    assert "どれでもないパス" in other_body.text
    assert config_file.is_error
    assert "ValidationFailedError" in config_file.text
    assert "operations[0].path" in config_file.text
    assert "配信元の設定" in config_file.text
    assert "どれでもないパス" in config_file.text
    assert script_file.is_error
    assert "ValidationFailedError" in script_file.text
    assert "generators[generate]" in script_file.text
    assert excluded_file.is_error
    assert "ValidationFailedError" in excluded_file.text
    assert "drafts" in excluded_file.text
    assert "除外したファイル" in excluded_file.text
    assert schema_file.is_error
    assert "ValidationFailedError" in schema_file.text
    assert "documents[notes].schema" in schema_file.text
    assert records_index.is_error
    assert "ValidationFailedError" in records_index.text
    assert "notes" in records_index.text
    assert "管理用の YAML" in records_index.text
    assert document_file.is_error
    assert "ValidationFailedError" in document_file.text
    assert "doc-1" in document_file.text
    assert with_body.is_error
    assert "ValidationFailedError" in with_body.text
    assert "既にあります" in with_body.text
    assert "@body を除き" in with_body.text
    assert (worktree / "notes" / "index.yaml").read_text(encoding="utf-8") == NOTES
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == NOTE_1
    assert (worktree / "notes" / "n6.md").read_text(encoding="utf-8") == "# n6\n"
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == doc_1_before
    assert (worktree / "project-index.yaml").read_text(encoding="utf-8") == config_before
    assert (worktree / "scripts" / "generate.py").read_text(encoding="utf-8") == GENERATE_SCRIPT
    assert (worktree / "drafts" / "skip.yaml").read_text(encoding="utf-8") == SKIPPED_DRAFT
    assert (worktree / "schemas" / "notes.schema.yaml").read_text(encoding="utf-8") == schema_before


def test_normal_when_disk_storage(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """disk の配信元はクローン本体へ書き、created・updated を付ける（正常系）。"""
    # 準備
    config = sample_config_text('ids:\n  format: "{kind}-{slug}"\n', name="company")
    company = make_source(
        "company", sample_file_set(**{"project-index.yaml": config}), storage="disk"
    )
    env = make_server(company)
    cwd = str(company.folder)
    # 実行
    created = env.call(
        "write_docs",
        cwd=cwd,
        source="company",
        operations=[{"op": "create", "kind": "sample", "data": {"name": "メモ 1"}}],
    )
    target = company.folder / "docs" / f"{dig(created.data, 'results', 0, 'id')}.yaml"
    first = load_yaml(target.read_text(encoding="utf-8"))
    updated = env.call(
        "write_docs",
        cwd=cwd,
        source="company",
        operations=[
            _update(
                str(dig(created.data, "results", 0, "id")),
                str(dig(created.data, "results", 0, "version")),
                set={"description": "追記"},
            )
        ],
    )
    second = load_yaml(target.read_text(encoding="utf-8"))
    # 検証
    assert not created.is_error
    assert "TargetIsCloneError" not in created.text
    assert dig(created.data, "results", 0, "status") == "created"
    assert first["created"]
    assert first["updated"]
    assert dig(updated.data, "results", 0, "status") == "updated"
    assert second["created"] == first["created"]
    assert str(second["updated"]) > str(first["updated"])


# 最上位の refs と functions[0].refs を持つ n1
NESTED_N1 = (
    "id: n1\nname: n1\nrefs:\n  - {to: n2, type: references}\n"
    "functions:\n  - name: f\n    refs:\n      - {to: n3, type: references}\n"
)


def test_error_when_recursive_metadata_key_written(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    nested_file_set: Callable[..., dict[str, str]],
) -> None:
    """**.{列名} の対応を持つ共通のキーは、書き込む場所を 1 つに決められないため断る（異常系）。"""
    # 準備
    files = nested_file_set(NESTED_N1)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "nested" / "n1.yaml"
    before = target.read_text(encoding="utf-8")
    link = [{"to": "n2", "type": "references"}]
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    first = env.call(
        "write_docs",
        operations=[_update("n1", _version(target), set={"related": link})],
        **arguments,
    )
    second = env.call(
        "write_docs", operations=[_update("n1", _version(target), unset=["related"])], **arguments
    )
    third = env.call(
        "write_docs",
        operations=[
            {"op": "create", "kind": "nested", "data": {"id": "n4", "name": "n4", "related": link}}
        ],
        **arguments,
    )
    unchanged = target.read_text(encoding="utf-8")
    fourth = env.call(
        "write_docs", operations=[_update("n1", _version(target), set={"refs": link})], **arguments
    )
    # 検証
    assert first.is_error
    assert "InvalidArgumentError" in first.text
    assert "operations[0].set.related" in first.text
    assert second.is_error
    assert "operations[0].unset" in second.text
    assert third.is_error
    assert "operations[0].data.related" in third.text
    assert not (worktree / "nested" / "n4.yaml").exists()
    assert unchanged == before
    assert all("functions[0].refs" in result.text for result in (first, second, third))
    assert not fourth.is_error
    after = load_yaml(target.read_text(encoding="utf-8"))
    assert after["refs"] == link
    assert after["functions"] == load_yaml(before)["functions"]


# 文書 1 が、関連・参照の型の値・Markdown のリンク・クラス図の click で文書 2 を指す
REFERRER_DOC = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "ref: 'doc-2#items[a]'\n"
    "related:\n"
    "  - to: doc-2\n"
    "    type: references\n"
    "description: |-\n"
    "  [文書 2](id:doc-2) と [文書 20](id:doc-20)\n"
    '  click N href "id:doc-2#items[a]"\n'
)
# 目次の種類（`docs/index.yaml`）を持ち、sample から目次を除く配信元の設定
INDEX_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: sample\n"
    "    paths: [docs/*.yaml]\n"
    "    exclude: [index.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "  - id: index\n"
    "    paths: [docs/index.yaml]\n"
    "    schema: schemas/index.schema.yaml\n"
    "    metadata:\n"
    "      id: page_id\n"
)
INDEX_SCHEMA = "type: object\n"
INDEX_DOC = "items:\n  - page: doc-2.yaml\n  - page: doc-1.yaml\n"
# ID の列の値を持たない（ID がパスの）本文のファイルを持つ行
PATH_ID_ROW = (
    "  - id: files\n"
    "    paths: [notes/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
PATH_ID_FILES = "files:\n  - path: n1.md\n    name: メモ 1\n  - path: n2.md\n    name: メモ 2\n"


# 文書 2 を `id:` のリンクと相対パスのリンクで指す本文のファイル（`notes/n1.md`）
REFERRER_BODY = (
    "[文書 2](id:doc-2#items[a])\n"
    "[文書 2](../docs/doc-2.yaml)\n"
    "[文書 20](id:doc-20) と、リンクでない文の doc-2\n"
)


def _rename(doc_id: str, version: str, **operation: object) -> dict[str, object]:
    """`rename` の操作を作る。"""
    return {"op": "rename", "id": doc_id, "expected_version": version, **operation}


def test_normal_when_rename(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
    sample_config_text: Callable[..., str],
) -> None:
    """`rename` で ID とファイル名を変え、同じ配信元の参照元を書き換える（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "docs/doc-1.yaml": REFERRER_DOC,
            "docs/doc-3.yaml": sample_doc_text("doc-3", "文書 3"),
            "project-index.yaml": sample_config_text(NOTES_ROW),
            "schemas/notes.schema.yaml": NOTES_SCHEMA,
            "notes/index.yaml": NOTES,
            "notes/n1.md": REFERRER_BODY,
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    operation = _rename("doc-2", _version(worktree / "docs" / "doc-2.yaml"), new_id="doc-9")
    doc_3 = (worktree / "docs" / "doc-3.yaml").read_text(encoding="utf-8")
    n1_version = value_hash([{"id": "n1", "path": "n1.md"}, REFERRER_BODY])
    # 実行
    tried = env.call("write_docs", **common, operations=[operation], dry_run=True)
    tried_exists = (worktree / "docs" / "doc-2.yaml").exists()
    tried_body = (worktree / "notes" / "n1.md").read_text(encoding="utf-8")
    renamed = env.call("write_docs", **common, operations=[operation])
    searched = env.call(
        "search_docs",
        **common,
        filter={"field": "id", "op": "eq", "values": ["doc-2", "doc-9"]},
        format="json",
    )
    # 検証
    results = {dig(item, "id"): item for item in as_yaml_list(dig(tried.data, "results"))}
    first = dig(results, "doc-9")
    referrer = dig(results, "doc-1")
    note = dig(results, "n1")
    written_note = next(
        item for item in as_yaml_list(dig(renamed.data, "results")) if dig(item, "id") == "n1"
    )
    text = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    assert tried.data["applied"] is False
    assert tried_exists
    assert dig(first, "status") == "renamed"
    assert dig(first, "id") == "doc-9"
    assert dig(first, "renamed_from") == "doc-2"
    assert dig(first, "path") == "docs/doc-9.yaml"
    assert dig(referrer, "index") == 0
    assert dig(referrer, "id") == "doc-1"
    assert dig(referrer, "status") == "updated"
    assert len(as_yaml_list(dig(referrer, "references"))) == 4
    assert not renamed.is_error
    assert not (worktree / "docs" / "doc-2.yaml").exists()
    assert load_yaml((worktree / "docs" / "doc-9.yaml").read_text(encoding="utf-8")) == {
        "id": "doc-9",
        "name": "文書 2",
        "description": "2 件目",
        "tags": ["a", "b"],
    }
    assert text == (
        "id: doc-1\n"
        "name: 文書 1\n"
        "ref: 'doc-9#items[a]'\n"
        "related:\n"
        "  - to: doc-9\n"
        "    type: references\n"
        "description: |-\n"
        "  [文書 2](id:doc-9) と [文書 20](id:doc-20)\n"
        '  click N href "id:doc-9#items[a]"\n'
    )
    assert (worktree / "docs" / "doc-3.yaml").read_text(encoding="utf-8") == doc_3
    assert [dig(item, "id") for item in as_yaml_list(dig(searched.data, "items"))] == ["doc-9"]
    assert len(as_yaml_list(dig(tried.data, "results"))) == 3
    assert dig(note, "index") == 0
    assert dig(note, "status") == "updated"
    assert dig(note, "references") == [
        {"path": "@body", "before": "id:doc-2", "after": "id:doc-9"},
        {"path": "@body", "before": "../docs/doc-2.yaml", "after": "../docs/doc-9.yaml"},
    ]
    assert "@@ notes/n1.md" in contents(dig(note, "diff"))
    assert tried_body == REFERRER_BODY
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == (
        "[文書 2](id:doc-9#items[a])\n"
        "[文書 2](../docs/doc-9.yaml)\n"
        "[文書 20](id:doc-20) と、リンクでない文の doc-2\n"
    )
    assert (worktree / "notes" / "index.yaml").read_text(encoding="utf-8") == NOTES
    assert dig(written_note, "version") != n1_version


def test_normal_when_rename_path_only(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """`new_path` だけの `rename` でファイルを移し、パスで指す参照元を書き換える（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": INDEX_CONFIG,
            "schemas/index.schema.yaml": INDEX_SCHEMA,
            "docs/index.yaml": INDEX_DOC,
            "docs/doc-1.yaml": REFERRER_DOC,
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    doc_1 = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    operation = _rename(
        "doc-2", _version(worktree / "docs" / "doc-2.yaml"), new_path="docs/doc-2-old.yaml"
    )
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[operation]
    )
    # 検証
    assert not result.is_error
    assert str(dig(result.data, "results", 0, "id")) == "doc-2"
    assert dig(result.data, "results", 0, "path") == "docs/doc-2-old.yaml"
    assert not (worktree / "docs" / "doc-2.yaml").exists()
    assert load_yaml((worktree / "docs" / "doc-2-old.yaml").read_text(encoding="utf-8"))["id"] == (
        "doc-2"
    )
    assert (worktree / "docs" / "index.yaml").read_text(encoding="utf-8") == (
        "items:\n  - page: doc-2-old.yaml\n  - page: doc-1.yaml\n"
    )
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == doc_1


def test_normal_when_rename_body_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    sample_doc_text: Callable[..., str],
) -> None:
    """`records`・`body_file` の行の文書を `new_path` で改名し、要素と本文のファイルを移す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(PATH_ID_ROW),
            "schemas/files.schema.yaml": INDEX_SCHEMA,
            "notes/files.yaml": PATH_ID_FILES,
            "notes/n1.md": "# n1\n",
            "notes/n2.md": "# n2\n",
            "docs/doc-1.yaml": sample_doc_text(
                "doc-1", "文書 1", related=[{"to": "notes/n1.md", "type": "references"}]
            ),
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    version = value_hash([{"path": "n1.md", "name": "メモ 1"}, "# n1\n"])
    # 実行
    renamed = env.call(
        "write_docs",
        **common,
        operations=[_rename("notes/n1.md", version, new_path="notes/sub/n9.md")],
    )
    refused = env.call(
        "write_docs",
        **common,
        operations=[
            _rename(
                "notes/n2.md",
                value_hash([{"path": "n2.md", "name": "メモ 2"}, "# n2\n"]),
                new_id="n2",
            )
        ],
    )
    checked = env.call_admin("check_project", path=str(worktree), format="json")
    # 検証
    assert not renamed.is_error
    assert str(dig(renamed.data, "results", 0, "id")) == "notes/sub/n9.md"
    assert load_yaml((worktree / "notes" / "files.yaml").read_text(encoding="utf-8")) == {
        "files": [{"path": "sub/n9.md", "name": "メモ 1"}, {"path": "n2.md", "name": "メモ 2"}]
    }
    assert (worktree / "notes" / "sub" / "n9.md").read_text(encoding="utf-8") == "# n1\n"
    assert not (worktree / "notes" / "n1.md").exists()
    assert load_yaml((worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8"))["related"] == [
        {"to": "notes/sub/n9.md", "type": "references"}
    ]
    assert "notes/n1.md" not in checked.text
    assert "notes/sub/n9.md" not in checked.text
    assert refused.is_error
    assert "InvalidArgumentError" in refused.text
    assert (worktree / "notes" / "n2.md").exists()


def test_error_when_rename_id_exists(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """`new_id` が既にある文書の ID と重なる `rename` を断る（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    doc_1 = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    doc_2 = (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8")
    operation = _rename("doc-2", _version(worktree / "docs" / "doc-2.yaml"), new_id="doc-1")
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[operation]
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0].new_id" in result.text
    assert "doc-1 は既にあります" in result.text
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == doc_1
    assert (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8") == doc_2


@pytest.mark.parametrize(
    ("new_path", "reason"),
    [
        pytest.param("other/doc-2.yaml", "paths に該当しない", id="outside_paths"),
        pytest.param("docs/doc-1.yaml", "既にあります", id="exists"),
    ],
)
def test_error_when_rename_path_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    new_path: str,
    reason: str,
) -> None:
    """配置先に該当しない `new_path` と既にあるファイルを指す `new_path` を断る（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    doc_2 = (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8")
    operation = _rename("doc-2", _version(worktree / "docs" / "doc-2.yaml"), new_path=new_path)
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[operation]
    )
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert new_path in result.text
    assert reason in result.text
    assert (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8") == doc_2
    assert not (worktree / "other").exists()


CHARS_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: asset\n"
    "    paths: [chars/*/*.yaml]\n"
    "    exclude: [chars/*/definition.yaml]\n"
    "    schema: schemas/note.schema.yaml\n"
    "  - id: definition\n"
    "    paths: [chars/*/definition.yaml]\n"
    "    schema: schemas/definition.schema.yaml\n"
    "  - id: items\n"
    "    paths: [items/list.yaml]\n"
    "    schema: schemas/note.schema.yaml\n"
    "    records: items\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [asset]\n"
)
# ID の列を持たない種類 definition のスキーマ（文書の ID は配信元の直下からのパス）
DEFINITION_SCHEMA = (
    "type: object\n"
    "additionalProperties: false\n"
    "required: [name]\n"
    "properties:\n"
    "  name: {type: string}\n"
)


def _create(kind: str, doc_id: str, new_path: str | None = None) -> dict[str, object]:
    """`create` の操作を作る（`new_path` を省けば今までどおり配置先を決める）。"""
    operation: dict[str, object] = {
        "op": "create",
        "kind": kind,
        "data": {"id": doc_id, "name": doc_id},
    }
    if new_path is not None:
        operation["new_path"] = new_path
    return operation


def test_normal_when_create_with_new_path(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """`create` の `new_path` で、フォルダの階層に glob を持つ種類の文書を指定したパスに作成する（正常系）。"""
    # 準備
    direct = make_direct_commit_source(
        config=CHARS_CONFIG,
        files={"chars/.keep": "", "schemas/definition.schema.yaml": DEFINITION_SCHEMA},
    )
    env = make_server(direct.spec)

    def write(operation: dict[str, object]) -> ToolResult:
        return env.call(
            "write_docs", cwd=str(direct.folder), worktree=str(direct.x), operations=[operation]
        )

    # 実行
    first = write(_create("asset", "a1", "chars/c1/a1.yaml"))
    # ID の列を持たない種類: 操作の id を省き、id を持たない data で作成する
    second = write(
        {
            "op": "create",
            "kind": "definition",
            "new_path": "chars/c1/definition.yaml",
            "data": {"name": "c1 の立ち絵の定義"},
        }
    )
    third = write(_create("asset", "a3"))
    fourth = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[_create("asset", "a2", "chars/c2/a2.yaml")],
        commit={"message": "docs: 表情を追加する"},
    )
    # 検証
    listed = env.call(
        "search_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        source="sample",
        filter={"field": "id", "op": "eq", "values": ["a1", "chars/c1/definition.yaml"]},
        fields=["kind"],
        format="json",
    )
    kinds = {
        dig(item, "id"): dig(item, "values", "kind")
        for item in as_yaml_list(dig(listed.data, "items"))
    }
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=%s", remote_after).split("\n")
    assert not first.is_error, first.text
    assert dig(first.data, "results", 0, "status") == "created"
    assert str(dig(first.data, "results", 0, "id")) == "a1"
    assert not second.is_error, second.text
    assert dig(second.data, "results", 0, "status") == "created"
    assert str(dig(second.data, "results", 0, "id")) == "chars/c1/definition.yaml"
    assert (direct.x / "chars/c1/a1.yaml").is_file()
    assert (direct.x / "chars/c1/definition.yaml").read_text(encoding="utf-8") == (
        "name: c1 の立ち絵の定義\n"
    )
    assert kinds["a1"] == "asset"
    assert kinds["chars/c1/definition.yaml"] == "definition"
    assert third.is_error
    assert "asset の新しい文書の配置先を決められません" in third.text
    assert not fourth.is_error, fourth.text
    assert dig(fourth.data, "results", 0, "status") == "created"
    assert dig(fourth.data, "commit", "sha") == remote_after
    assert changed[0] == "docs: 表情を追加する"
    assert "chars/c2/a2.yaml" in changed[1:]
    assert (direct.develop / "chars/c2/a2.yaml").is_file()


@pytest.mark.parametrize(
    ("kind", "new_path", "reason"),
    [
        pytest.param(
            "asset",
            "other/a2.yaml",
            "paths に該当しないか exclude に該当します",
            id="outside_paths",
        ),
        pytest.param(
            "asset",
            "chars/c1/definition.yaml",
            "paths に該当しないか exclude に該当します",
            id="excluded",
        ),
        pytest.param("asset", "chars/c1/a1.yaml", "は既にあります", id="exists"),
        pytest.param("asset", "../outside/a2.yaml", "配信元の外を指します", id="parent"),
        pytest.param("asset", "{tmp}/a2.yaml", "配信元の外を指します", id="absolute"),
    ],
)
def test_error_when_create_path_invalid(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    kind: str,
    new_path: str,
    reason: str,
) -> None:
    """配置先に該当しない・既にあるファイル・配信元の外を指す `create` の `new_path` を断る（異常系）。"""
    # 準備
    existing = "id: a1\nname: 既存\n"
    direct = make_direct_commit_source(
        config=CHARS_CONFIG,
        files={"chars/c1/a1.yaml": existing, "schemas/definition.schema.yaml": DEFINITION_SCHEMA},
    )
    env = make_server(direct.spec)
    before = sorted(
        str(path.relative_to(direct.x)) for path in direct.x.rglob("*") if ".git" not in path.parts
    )
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        operations=[_create(kind, "a9", new_path.format(tmp=tmp_path))],
    )
    # 検証
    after = sorted(
        str(path.relative_to(direct.x)) for path in direct.x.rglob("*") if ".git" not in path.parts
    )
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert "operations[0].new_path" in result.text
    assert reason in result.text
    assert after == before
    assert (direct.x / "chars/c1/a1.yaml").read_text(encoding="utf-8") == existing
    assert not (direct.x.parent / "outside").exists()
    assert not (tmp_path / "a2.yaml").exists()


ASPECTS_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: aspect\n"
    "    paths: [aspects/common.yaml, aspects/*.yaml]\n"
    "    exclude: [aspects/draft.yaml]\n"
    "    schema: schemas/note.schema.yaml\n"
    "    records: items\n"
    "  - id: notes\n"
    "    paths: [notes/index.yaml]\n"
    "    schema: schemas/notes.schema.yaml\n"
    "    records: items\n"
    "    body_file: path\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [aspect]\n"
)
ASPECT_COMMON = "items:\n  - id: c1\n    name: 共通\n"
ASPECT_REQ = "items:\n  - id: r1\n    name: 要件\n"
ASPECT_NOTES = "items:\n  - id: n1\n    path: n1.md\n"


def _aspects_files() -> dict[str, str]:
    """ファイルを分けて要素を持つ種類 `aspect` と、本文のファイルを持つ種類 `notes` のファイルを返す。"""
    return {
        "aspects/common.yaml": ASPECT_COMMON,
        "aspects/req.yaml": ASPECT_REQ,
        "notes/index.yaml": ASPECT_NOTES,
        "notes/n1.md": "# n1\n",
        "schemas/notes.schema.yaml": NOTES_SCHEMA,
    }


def test_normal_when_create_records_with_new_path(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """`records` を持つ行の `create` の `new_path` で、要素を追加する既にある管理用の YAML を選ぶ（正常系）。"""
    # 準備
    direct = make_direct_commit_source(config=ASPECTS_CONFIG, files=_aspects_files())
    env = make_server(direct.spec)

    def write(operation: dict[str, object]) -> ToolResult:
        return env.call(
            "write_docs", cwd=str(direct.folder), worktree=str(direct.x), operations=[operation]
        )

    # 実行
    first = write(_create("aspect", "r2", "aspects/req.yaml"))
    second = write(
        {
            "op": "create",
            "kind": "notes",
            "new_path": "notes/index.yaml",
            "data": {"id": "n7", "path": "n7.md", "@body": "n7 の本文\n"},
        }
    )
    third = write(_create("aspect", "c2"))
    listed = env.call(
        "search_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        source="sample",
        filter={"field": "id", "op": "eq", "values": ["r2"]},
        fields=["kind"],
        format="json",
    )
    fourth = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[_create("aspect", "r3", "aspects/req.yaml")],
        commit={"message": "docs: 要件の観点を追加する"},
    )
    # 検証
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=%s", remote_after).split("\n")
    for result in (first, second, third):
        assert not result.is_error, result.text
        assert dig(result.data, "results", 0, "status") == "created"
        assert str(dig(result.data, "results", 0, "version"))
    assert [
        str(dig(first.data, "results", 0, "id")),
        str(dig(second.data, "results", 0, "id")),
    ] == [
        "r2",
        "n7",
    ]
    assert str(dig(third.data, "results", 0, "id")) == "c2"
    assert load_yaml((direct.x / "aspects/req.yaml").read_text(encoding="utf-8"))["items"] == [
        {"id": "r1", "name": "要件"},
        {"id": "r2", "name": "r2"},
    ]
    assert load_yaml((direct.x / "aspects/common.yaml").read_text(encoding="utf-8"))["items"] == [
        {"id": "c1", "name": "共通"},
        {"id": "c2", "name": "c2"},
    ]
    assert [dig(item, "values", "kind") for item in as_yaml_list(dig(listed.data, "items"))] == [
        "aspect"
    ]
    assert load_yaml((direct.x / "notes/index.yaml").read_text(encoding="utf-8"))["items"] == [
        {"id": "n1", "path": "n1.md"},
        {"id": "n7", "path": "n7.md"},
    ]
    assert (direct.x / "notes/n7.md").read_text(encoding="utf-8") == "n7 の本文\n"
    assert not fourth.is_error, fourth.text
    assert dig(fourth.data, "commit", "sha") == remote_after
    assert changed[0] == "docs: 要件の観点を追加する"
    assert "aspects/req.yaml" in changed[1:]
    assert load_yaml((direct.develop / "aspects/req.yaml").read_text(encoding="utf-8"))[
        "items"
    ] == [{"id": "r1", "name": "要件"}, {"id": "r3", "name": "r3"}]
    assert (direct.develop / "aspects/common.yaml").read_text(encoding="utf-8") == ASPECT_COMMON


ENTRIES_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    f"{RULE_ENTRY_ROW}"
    "  - id: memo_file\n"
    "    paths: [memo/files.yaml]\n"
    "    schema: schemas/memo-file.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [rule_entry]\n"
)
# ID の列を持たず、本文のファイルを持つ要素の種類 memo_file のスキーマ
MEMO_FILE_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  files:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      required: [path]\n"
    "      properties:\n"
    "        path: {type: string}\n"
)


def _entries_files() -> dict[str, str]:
    """ID の列を持たない要素の種類 `rule_entry`・`memo_file` のファイルを返却する。"""
    return {
        "rules.yaml": RULE_ENTRIES,
        "rules/extra.yaml": "rules: []\n",
        "memo/files.yaml": "files: []\n",
        "schemas/rule-entry.schema.yaml": RULE_ENTRY_SCHEMA,
        "schemas/memo-file.schema.yaml": MEMO_FILE_SCHEMA,
    }


# 標準入力の配列のうち、本文が `NG` の要素ごとに `index` つきの違反を出す検査のスクリプト
NG_BODY_SCRIPT = (
    "import json, sys\n"
    "items = json.loads(sys.stdin.read())\n"
    "print(json.dumps([\n"
    "    {'index': index, 'path': 'path', 'rule': 'NG は使用できない'}\n"
    "    for index, item in enumerate(items)\n"
    "    if item['body'] == 'NG'\n"
    "]))\n"
)


def test_normal_when_not_atomic_records(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
) -> None:
    """`atomic: false` で、同じ管理用の YAML への操作のうち失敗した操作の要素と本文のファイルを残さず、ほかの操作のみを書き込む（正常系）。"""
    # 準備
    config = ENTRIES_CONFIG.replace(
        "    body_file: path\n", "    body_file: path\n    validators: [ng_body]\n"
    ) + (
        "validators:\n"
        "  - id: ng_body\n"
        "    run: [python3, scripts/ng_body.py]\n"
        "    input: documents\n"
    )
    files = {
        **_entries_files(),
        "rules.yaml": "# ルールの一覧\nrules:\n  - name: 既存のルール\n",
        "scripts/ng_body.py": NG_BODY_SCRIPT,
    }
    direct = make_direct_commit_source(config=config, files=files)
    env = make_server(direct.spec)

    def write(*operations: dict[str, object]) -> ToolResult:
        return env.call(
            "write_docs",
            cwd=str(direct.folder),
            worktree=str(direct.x),
            operations=list(operations),
            atomic=False,
        )

    def versions(kind: str) -> dict[YamlValue, YamlValue]:
        found = env.call(
            "search_docs",
            cwd=str(direct.folder),
            worktree=str(direct.x),
            source="sample",
            filter={"field": "kind", "op": "eq", "values": [kind]},
            format="json",
        )
        return {
            dig(item, "id"): dig(item, "values", "version")
            for item in as_yaml_list(dig(found.data, "items"))
        }

    before = versions("rule_entry")
    # 実行
    first = write(
        {"op": "create", "kind": "rule_entry", "data": {"name": "ルール A"}},
        {"op": "create", "kind": "rule_entry", "data": {"name": 1}},
        {
            "op": "update",
            "id": "rules.yaml#0",
            "expected_version": before["rules.yaml#0"],
            "set": {"name": "更新したルール"},
        },
        {"op": "create", "kind": "rule_entry", "data": {"name": "ルール B"}},
    )
    rules = versions("rule_entry")
    second = write(
        {"op": "create", "kind": "memo_file", "data": {"path": "m0.md", "@body": "# メモ 0\n"}},
        {"op": "create", "kind": "memo_file", "data": {"path": "m1.md", "@body": "NG"}},
        {"op": "create", "kind": "memo_file", "data": {"path": "m2.md", "@body": "# メモ 2\n"}},
    )
    memos = versions("memo_file")
    # 検証
    assert not first.is_error, first.text
    first_results = objects(first.data["results"])
    assert first.data["applied"] is True
    assert [item["status"] for item in first_results] == [
        "created",
        "failed",
        "updated",
        "created",
    ]
    assert str(dig(first_results, 1, "errors", 0, "path")).startswith("operations[1]")
    rules_text = (direct.x / "rules.yaml").read_text(encoding="utf-8")
    assert rules_text.startswith("# ルールの一覧\n")
    assert load_yaml(rules_text) == {
        "rules": [{"name": "更新したルール"}, {"name": "ルール A"}, {"name": "ルール B"}]
    }
    assert rules == {
        "rules.yaml#0": first_results[2]["version"],
        "rules.yaml#1": first_results[0]["version"],
        "rules.yaml#2": first_results[3]["version"],
    }
    assert [first_results[index]["id"] for index in (0, 2, 3)] == [
        "rules.yaml#1",
        "rules.yaml#0",
        "rules.yaml#2",
    ]
    assert not second.is_error, second.text
    second_results = objects(second.data["results"])
    assert second.data["applied"] is True
    assert [item["status"] for item in second_results] == ["created", "failed", "created"]
    assert str(dig(second_results, 1, "errors", 0, "path")).startswith("operations[1]")
    assert dig(second_results, 1, "errors", 0, "rule") == "ng_body: NG は使用できない"
    assert load_yaml((direct.x / "memo/files.yaml").read_text(encoding="utf-8")) == {
        "files": [{"path": "m0.md"}, {"path": "m2.md"}]
    }
    assert sorted(path.name for path in (direct.x / "memo").glob("*.md")) == ["m0.md", "m2.md"]
    assert (direct.x / "memo/m0.md").read_text(encoding="utf-8") == "# メモ 0\n"
    assert (direct.x / "memo/m2.md").read_text(encoding="utf-8") == "# メモ 2\n"
    assert memos == {
        "memo/m0.md": second_results[0]["version"],
        "memo/m2.md": second_results[2]["version"],
    }


@pytest.mark.parametrize(
    "ids",
    [
        pytest.param('ids:\n  format: "{kind}-{slug}"\n', id="with_ids_format"),
        pytest.param("", id="without_ids_format"),
    ],
)
def test_normal_when_create_records_without_id_key(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    ids: str,
) -> None:
    """要素のスキーマが ID の列を持たない `records` の種類の `create` で、`data` に ID を加えずに追加し、読み込みと同じ ID を返却する（正常系）。"""
    # 準備
    direct = make_direct_commit_source(config=ENTRIES_CONFIG + ids, files=_entries_files())
    env = make_server(direct.spec)

    def write(*operations: dict[str, object]) -> ToolResult:
        return env.call(
            "write_docs",
            cwd=str(direct.folder),
            worktree=str(direct.x),
            operations=list(operations),
        )

    # 実行
    first = write(
        {"op": "create", "kind": "rule_entry", "data": {"name": "ルール A"}},
        {"op": "create", "kind": "rule_entry", "data": {"name": "ルール B"}},
    )
    second = write(
        {
            "op": "create",
            "kind": "rule_entry",
            "new_path": "rules/extra.yaml",
            "data": {"name": "ルール C"},
        }
    )
    third = write(
        {"op": "create", "kind": "memo_file", "data": {"path": "m1.md", "@body": "# メモ 1\n"}}
    )
    listed = env.call(
        "search_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        source="sample",
        filter={
            "field": "id",
            "op": "eq",
            "values": ["rules.yaml#1", "rules.yaml#2", "rules/extra.yaml#0", "memo/m1.md"],
        },
        format="json",
    )
    fourth = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[{"op": "create", "kind": "rule_entry", "data": {"name": "ルール D"}}],
        commit={"message": "docs: ルールを追加する"},
    )
    # 検証
    created = [
        (dig(item, "status"), dig(item, "id"), dig(item, "version"))
        for result in (first, second, third)
        for item in as_yaml_list(dig(result.data, "results"))
    ]
    found = {
        dig(item, "id"): dig(item, "values", "version")
        for item in as_yaml_list(dig(listed.data, "items"))
    }
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=%s", remote_after).split("\n")
    assert [(status, doc_id) for status, doc_id, _ in created] == [
        ("created", "rules.yaml#1"),
        ("created", "rules.yaml#2"),
        ("created", "rules/extra.yaml#0"),
        ("created", "memo/m1.md"),
    ]
    assert found == {doc_id: version for _, doc_id, version in created}
    assert load_yaml((direct.x / "rules.yaml").read_text(encoding="utf-8")) == {
        "rules": [{"name": "既存のルール"}, {"name": "ルール A"}, {"name": "ルール B"}]
    }
    assert load_yaml((direct.x / "rules/extra.yaml").read_text(encoding="utf-8")) == {
        "rules": [{"name": "ルール C"}]
    }
    assert load_yaml((direct.x / "memo/files.yaml").read_text(encoding="utf-8")) == {
        "files": [{"path": "m1.md"}]
    }
    assert (direct.x / "memo/m1.md").read_text(encoding="utf-8") == "# メモ 1\n"
    assert not fourth.is_error, fourth.text
    assert dig(fourth.data, "results", 0, "status") == "created"
    assert dig(fourth.data, "results", 0, "id") == "rules.yaml#1"
    assert dig(fourth.data, "commit", "sha") == remote_after
    assert changed[0] == "docs: ルールを追加する"
    assert "rules.yaml" in changed[1:]
    assert load_yaml(run_git(direct.bare, "show", "develop:rules.yaml")) == {
        "rules": [{"name": "既存のルール"}, {"name": "ルール D"}]
    }


def test_error_when_create_records_id_not_allowed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
) -> None:
    """要素のスキーマが ID の列を許可しない種類の `create` に操作の `id` を指定すると、スキーマの違反で断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(config=ENTRIES_CONFIG, files=_entries_files())
    env = make_server(direct.spec)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        operations=[
            {
                "op": "create",
                "kind": "rule_entry",
                "id": "rule_entry-x",
                "data": {"name": "ルール X"},
            }
        ],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0]" in result.text
    assert "'id' was unexpected" in result.text
    assert (direct.x / "rules.yaml").read_text(encoding="utf-8") == RULE_ENTRIES


@pytest.mark.parametrize(
    ("new_path", "reason"),
    [
        pytest.param(
            "other/x.yaml", "paths に該当しないか exclude に該当します", id="outside_paths"
        ),
        pytest.param(
            "aspects/draft.yaml", "paths に該当しないか exclude に該当します", id="excluded"
        ),
        pytest.param("aspects/none.yaml", "new_path（aspects/none.yaml）がありません", id="absent"),
        pytest.param("../outside/x.yaml", "配信元の外を指します", id="parent"),
    ],
)
def test_error_when_create_records_path_invalid(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    new_path: str,
    reason: str,
) -> None:
    """`records` を持つ行の `create` で、配置先に該当しない・無いファイル・配信元の外を指す `new_path` を断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(config=ASPECTS_CONFIG, files=_aspects_files())
    env = make_server(direct.spec)
    before = sorted(
        str(path.relative_to(direct.x)) for path in direct.x.rglob("*") if ".git" not in path.parts
    )
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        operations=[_create("aspect", "r9", new_path)],
    )
    # 検証
    after = sorted(
        str(path.relative_to(direct.x)) for path in direct.x.rglob("*") if ".git" not in path.parts
    )
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert "operations[0].new_path" in result.text
    assert reason in result.text
    # 最初に該当した違反だけを返却する（aspects/draft.yaml は無いファイルでもある）
    assert result.text.count("operations[0].new_path") == 1
    assert after == before
    assert (direct.x / "aspects/common.yaml").read_text(encoding="utf-8") == ASPECT_COMMON
    assert (direct.x / "aspects/req.yaml").read_text(encoding="utf-8") == ASPECT_REQ
    assert not (direct.x.parent / "outside").exists()


ANYWHERE_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: anywhere\n"
    "    paths: ['**/*.yaml']\n"
    "    exclude: [project-index.yaml, schemas/note.schema.yaml, schemas/rule.schema.yaml]\n"
    "    schema: schemas/note.schema.yaml\n"
)


@pytest.mark.parametrize(
    "new_path",
    [
        pytest.param("../outside/a1.yaml", id="parent"),
        pytest.param("anywhere/../../outside/a1.yaml", id="parent_after_normalize"),
        pytest.param("{tmp}/a1.yaml", id="absolute"),
    ],
)
def test_error_when_rename_path_outside_source(
    tmp_path_factory: pytest.TempPathFactory,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    new_path: str,
) -> None:
    """`paths` が `**` で始まる種類でも、配信元の外を指す 1 ファイル 1 文書の `rename` の `new_path` を `paths` の照合より先に断る（異常系）。"""
    # 準備
    existing = "id: a1\nname: a1\n"
    direct = make_direct_commit_source(config=ANYWHERE_CONFIG, files={"anywhere/a1.yaml": existing})
    env = make_server(direct.spec)
    outside = tmp_path_factory.mktemp("outside")
    requested = new_path.format(tmp=outside)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.folder),
        worktree=str(direct.x),
        operations=[_rename("a1", _version(direct.x / "anywhere/a1.yaml"), new_path=requested)],
    )
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert "operations[0].new_path" in result.text
    assert f"new_path（{requested}）が配信元の外を指します" in result.text
    assert "配信元の直下からのパスを指定してください" in result.text
    assert (direct.x / "anywhere/a1.yaml").read_text(encoding="utf-8") == existing
    assert not (direct.x.parent / "outside").exists()
    assert not (outside / "a1.yaml").exists()


WORD_DOC_1 = (
    "id: doc-1\n"
    "name: 文書 1\n"
    "# コメントは残す\n"
    "description: '旧語'\n"
    "tags: [a]\n"
    "items:\n"
    "  - key: k1\n"
    "    label: 旧語と旧語\n"
    "notes:\n"
    "  旧語: 旧語\n"
)
WORD_DOC_2 = "id: doc-2\nname: 旧語\ntags: [a]\n"
WORD_DOC_3 = "id: doc-3\nname: 旧語\n"


def _replace_text(**operation: object) -> dict[str, object]:
    """タグ `a` の文書の `旧語` を置換する `replace_text` の操作を作る。"""
    return {
        "op": "replace_text",
        "filter": {"field": "tags", "op": "eq", "values": ["a"]},
        "old": "旧語",
        **operation,
    }


def _word_files(sample_file_set: Callable[..., dict[str, str]]) -> dict[str, str]:
    """タグ `a` の文書 2 件と持たない文書 1 件が `旧語` を持つ配信元のファイル一式を返す。"""
    return sample_file_set(
        **{
            "docs/doc-1.yaml": WORD_DOC_1,
            "docs/doc-2.yaml": WORD_DOC_2,
            "docs/doc-3.yaml": WORD_DOC_3,
        }
    )


# タグ `a` を持つ n1 と持たない n2 が、本文のファイルに `旧語` を持つ（要素の YAML は持たない）
WORD_NOTES = "items:\n  - id: n1\n    path: n1.md\n    tags: [a]\n  - id: n2\n    path: n2.md\n"
WORD_NOTE_1 = "# 旧語\n旧語と別の語\n"
WORD_NOTE_2 = "# 旧語\n"


def test_normal_when_replace_text(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`replace_text` で `filter` に該当する文書の配下の文字列を置換し、文書ごとの件数を返す（正常系）。"""
    # 準備
    files = {
        **_word_files(sample_file_set),
        "project-index.yaml": sample_config_text(NOTES_ROW),
        "schemas/notes.schema.yaml": NOTES_SCHEMA,
        "notes/index.yaml": WORD_NOTES,
        "notes/n1.md": WORD_NOTE_1,
        "notes/n2.md": WORD_NOTE_2,
    }
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    tried = env.call("write_docs", **common, operations=[_replace_text(new="新語")], dry_run=True)
    tried_text = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    replaced = env.call("write_docs", **common, operations=[_replace_text(new="新語")])
    replaced_1 = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    replaced_2 = (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8")
    replaced_note_1 = (worktree / "notes" / "n1.md").read_text(encoding="utf-8")
    replaced_note_2 = (worktree / "notes" / "n2.md").read_text(encoding="utf-8")
    replaced_notes = (worktree / "notes" / "index.yaml").read_text(encoding="utf-8")
    # 置換の前の内容に戻してから、`fields` で項目を絞る
    (worktree / "docs" / "doc-1.yaml").write_text(WORD_DOC_1, encoding="utf-8")
    (worktree / "docs" / "doc-2.yaml").write_text(WORD_DOC_2, encoding="utf-8")
    (worktree / "notes" / "n1.md").write_text(WORD_NOTE_1, encoding="utf-8")
    narrowed = env.call(
        "write_docs", **common, operations=[_replace_text(new="新語", fields=["items"])]
    )
    narrowed_1 = (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    narrowed_2 = (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8")
    narrowed_note_1 = (worktree / "notes" / "n1.md").read_text(encoding="utf-8")
    # 置換の前の内容に戻してから、`fields` で本文のファイルだけを置換する
    (worktree / "docs" / "doc-1.yaml").write_text(WORD_DOC_1, encoding="utf-8")
    body_only = env.call(
        "write_docs", **common, operations=[_replace_text(new="新語", fields=["@body"])]
    )
    # 検証
    assert tried.data["applied"] is False
    assert [
        (dig(i, "index"), dig(i, "id"), dig(i, "status"), dig(i, "count"))
        for i in as_yaml_list(dig(tried.data, "results"))
    ] == [
        (0, "doc-1", "updated", 4),
        (0, "doc-2", "updated", 1),
        (0, "n1", "updated", 2),
    ]
    assert all(dig(item, "diff") for item in as_yaml_list(dig(tried.data, "results")))
    assert "@@ notes/n1.md" in contents(dig(tried.data, "results", 2, "diff"))
    assert tried_text == WORD_DOC_1
    assert not replaced.is_error
    assert replaced_1 == (
        WORD_DOC_1.replace("'旧語'", "'新語'")
        .replace("旧語と旧語", "新語と新語")
        .replace("  旧語: 旧語\n", "  旧語: 新語\n")
    )
    assert replaced_2 == "id: doc-2\nname: 新語\ntags: [a]\n"
    assert (worktree / "docs" / "doc-3.yaml").read_text(encoding="utf-8") == WORD_DOC_3
    assert [
        (dig(item, "id"), dig(item, "count"))
        for item in as_yaml_list(dig(narrowed.data, "results"))
    ] == [("doc-1", 2)]
    assert narrowed_1 == WORD_DOC_1.replace("旧語と旧語", "新語と新語")
    assert narrowed_2 == WORD_DOC_2
    assert replaced_note_1 == "# 新語\n新語と別の語\n"
    assert replaced_note_2 == WORD_NOTE_2
    assert replaced_notes == WORD_NOTES
    assert narrowed_note_1 == WORD_NOTE_1
    assert [
        (dig(item, "id"), dig(item, "count"))
        for item in as_yaml_list(dig(body_only.data, "results"))
    ] == [("n1", 2)]
    assert (worktree / "notes" / "n1.md").read_text(encoding="utf-8") == "# 新語\n新語と別の語\n"
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == WORD_DOC_1


def test_error_when_replace_text_validation_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """置換した文書が 1 件でも検査に合格しなければ、どの文書も書き換えない（異常系）。"""
    # 準備
    one_line_name = SAMPLE_SCHEMA_ONE_LINE_NAME
    files = {**_word_files(sample_file_set), "schemas/sample.schema.yaml": one_line_name}
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    doc_3 = _version(worktree / "docs" / "doc-3.yaml")
    update = _update("doc-3", doc_3, set={"description": "書き換えた"})
    # 実行
    failed = env.call("write_docs", **common, operations=[_replace_text(new="新\n語")])
    partial = env.call(
        "write_docs",
        **common,
        operations=[_replace_text(new="新\n語"), update],
        atomic=False,
    )
    # 検証
    assert failed.is_error
    assert "ValidationFailedError" in failed.text
    assert "doc-2#name" in failed.text
    assert (worktree / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == WORD_DOC_1
    assert (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8") == WORD_DOC_2
    assert [dig(item, "status") for item in as_yaml_list(dig(partial.data, "results"))] == [
        "failed",
        "updated",
    ]
    assert (worktree / "docs" / "doc-2.yaml").read_text(encoding="utf-8") == WORD_DOC_2
    assert "書き換えた" in (worktree / "docs" / "doc-3.yaml").read_text(encoding="utf-8")


# `name` に改行を許可しないスキーマ
SAMPLE_SCHEMA_ONE_LINE_NAME = (
    "type: object\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string, pattern: '^[^\\n]+$'}\n"
)


def test_error_when_builtin_source_written(
    make_builtin_clone: Callable[[], Path],
    make_server: Callable[..., ServerEnv],
) -> None:
    """scope.write を持たない組み込みの配信元への書き込みを断る（異常系）。"""
    # 準備
    clone = make_builtin_clone()
    env = make_server()
    target = clone / "docs" / "flowchart" / "flowchart-metadata-draft.yaml"
    before = target.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(clone),
        source="project-index",
        operations=[_update("flowchart-metadata-draft", "0000000", set={"name": "新しい名前"})],
    )
    # 検証
    assert result.is_error
    assert "SourceNotWritableError" in result.text
    assert "project-index" in result.text
    assert target.read_text(encoding="utf-8") == before


NOTE_CREATE = {"op": "create", "kind": "note", "data": {"id": "n1", "name": "メモ 1"}}
NOTE_COMMIT = {"message": "docs: note を追加する"}


def _git_state(direct: DirectCommitSource, run_git: Callable[..., str]) -> tuple[str, str, str]:
    """リモートの develop・develop のワークツリーの HEAD・git status の組を返す。"""
    return (
        run_git(direct.bare, "rev-parse", "develop").strip(),
        run_git(direct.develop, "rev-parse", "HEAD").strip(),
        run_git(direct.develop, "status", "--porcelain").strip(),
    )


def test_normal_when_direct_commit(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットする（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    x_head = run_git(direct.x, "rev-parse", "HEAD").strip()
    clone_status = run_git(direct.folder, "status", "--porcelain")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    data = result.data
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=%s", remote_after).split("\n")
    assert not result.is_error, result.text
    assert data["applied"] is True
    assert dig(data, "results", 0, "status") == "created"
    assert dig(data, "commit", "branch") == "develop"
    assert dig(data, "commit", "retried") is False
    assert dig(data, "commit", "sha") == remote_after
    assert run_git(direct.bare, "rev-parse", f"{remote_after}~1").strip() == remote_before
    assert changed[0] == "docs: note を追加する"
    assert sorted(line for line in changed[1:] if line) == ["generated/notes.txt", "notes/n1.yaml"]
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == remote_after
    assert run_git(direct.develop, "status", "--porcelain").strip() == ""
    assert run_git(direct.x, "rev-parse", "HEAD").strip() == x_head
    assert run_git(direct.folder, "status", "--porcelain") == clone_status


def test_normal_when_direct_commit_keeps_other_changes(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットで他の未コミットの変更を残す（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    (direct.develop / "memo.txt").write_text("書きかけ\n", encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    sha = dig(result.data, "commit", "sha")
    changed = run_git(direct.bare, "show", "--name-only", "--format=", sha).split()
    assert not result.is_error, result.text
    assert "memo.txt" not in changed
    assert run_git(direct.develop, "status", "--porcelain").strip() == "M memo.txt"
    assert (direct.develop / "memo.txt").read_text(encoding="utf-8") == "書きかけ\n"


def test_normal_when_direct_commit_branch_overridden(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットのブランチを上書きする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(
        config=direct_commit_config(branches=("data",)), extra_branches=("data",)
    )
    env = make_server(direct.spec)
    develop_before = run_git(direct.bare, "rev-parse", "develop").strip()
    data_before = run_git(direct.bare, "rev-parse", "data").strip()
    develop_head = run_git(direct.develop, "rev-parse", "HEAD").strip()
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit={**NOTE_COMMIT, "branch": "data"},
    )
    # 検証
    data_after = run_git(direct.bare, "rev-parse", "data").strip()
    assert not result.is_error, result.text
    assert dig(result.data, "commit", "branch") == "data"
    assert dig(result.data, "commit", "sha") == data_after
    assert run_git(direct.bare, "rev-parse", f"{data_after}~1").strip() == data_before
    assert "notes/n1.yaml" in run_git(direct.bare, "show", "--name-only", "--format=", data_after)
    assert run_git(direct.bare, "rev-parse", "develop").strip() == develop_before
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == develop_head


def test_normal_when_direct_commit_remote_ahead(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    push_from_other_clone: Callable[..., str],
) -> None:
    """直コミットでリモートが先に進んでいる（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    ahead = push_from_other_clone(direct.bare, {"other.txt": "other\n"})
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    sha = dig(result.data, "commit", "sha")
    assert not result.is_error, result.text
    assert run_git(direct.bare, "rev-parse", "develop").strip() == sha
    assert run_git(direct.bare, "rev-parse", f"{sha}~1").strip() == ahead
    assert dig(result.data, "commit", "retried") is False


def test_normal_when_direct_commit_push_rejected_once(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    install_hook: Callable[..., None],
) -> None:
    """直コミットのプッシュが 1 回断られる（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    marker = direct.bare / "rejected-once"
    install_hook(
        direct.bare,
        "pre-receive",
        f'if [ ! -f "{marker}" ]; then touch "{marker}"; echo "try again" >&2; exit 1; fi\nexit 0',
    )
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    sha = dig(result.data, "commit", "sha")
    assert not result.is_error, result.text
    assert dig(result.data, "commit", "retried") is True
    assert run_git(direct.bare, "rev-parse", "develop").strip() == sha
    assert run_git(direct.bare, "rev-parse", f"{sha}~1").strip() == remote_before
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == sha


def test_normal_when_direct_commit_dry_run(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットを試しに書く（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    run_git(direct.folder, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
        dry_run=True,
    )
    # 検証
    assert not result.is_error, result.text
    assert result.data["applied"] is False
    assert dig(result.data, "results", 0, "diff")
    assert "commit" not in result.data
    assert _git_state(direct, run_git) == before


@dataclass
class _Target:
    """直コミットを呼ぶ配信元と作業場所。"""

    env: ServerEnv
    source_id: str
    cwd: Path
    # 参照（ブランチ・タグ）を比べるリポジトリと、作業ツリーの状態を比べるフォルダ
    refs: list[Path]
    trees: list[Path]


def _source_without_direct_commit(
    make_direct: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    **_: object,
) -> _Target:
    """direct_commit の無い sample。"""
    direct = make_direct(config=direct_commit_config().split("direct_commit:")[0])
    return _Target(
        make_server(direct.spec), "sample", direct.local, [direct.bare], [direct.develop]
    )


def _source_with_missing_kind(
    make_direct: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    **_: object,
) -> _Target:
    """direct_commit.kinds に documents[] に無い meme を持つ sample。"""
    direct = make_direct(config=direct_commit_config(kinds=("note", "meme")))
    return _Target(
        make_server(direct.spec), "sample", direct.local, [direct.bare], [direct.develop]
    )


def _disk_source(
    make_direct: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    *,
    make_source: Callable[..., SourceSpec],
    tmp_path: Path,
) -> _Target:
    """direct_commit を持つ disk の配信元 company。"""
    local = tmp_path / "local"
    local.mkdir(exist_ok=True)
    spec = make_source(
        "company",
        {
            "project-index.yaml": direct_commit_config().replace("name: sample", "name: company"),
            "schemas/note.schema.yaml": NOTE_SCHEMA,
            "schemas/rule.schema.yaml": DIRECT_RULE_SCHEMA,
            "scripts/list.py": NOTE_LIST_SCRIPT,
        },
        storage="disk",
    )
    spec.direct_commit_scope = [local]
    return _Target(make_server(spec), "company", local, [spec.folder], [spec.folder])


def _tree_state(target: _Target, run_git: Callable[..., str]) -> list[str]:
    """リポジトリの参照と、作業ツリーの状態を返す。"""
    return [run_git(path, "for-each-ref") for path in target.refs] + [
        run_git(path, "status", "--porcelain") for path in target.trees
    ]


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        pytest.param(_source_without_direct_commit, "直コミットの設定が無い", id="absent"),
        pytest.param(_source_with_missing_kind, "meme", id="missing-kind"),
        pytest.param(_disk_source, "disk の配信元である", id="disk"),
    ],
)
def test_error_when_direct_commit_not_configured(
    build: Callable[..., _Target],
    reason: str,
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットの設定が無い（異常系）。"""
    # 準備
    target = build(
        make_direct_commit_source, make_server, make_source=make_source, tmp_path=tmp_path
    )
    before = _tree_state(target, run_git)
    # 実行
    result = target.env.call(
        "write_docs",
        cwd=str(target.cwd),
        source=target.source_id,
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "DirectCommitNotConfiguredError" in result.text
    assert target.source_id in result.text
    assert reason in result.text
    assert _tree_state(target, run_git) == before


def test_error_when_direct_commit_kind_not_allowed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットを許可していない種類（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    operation = {"op": "create", "kind": "rule", "data": {"id": "r9", "name": "規約 9"}}
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "rule は直コミットを許可していない種類です" in result.text
    assert "index: 0" in result.text
    assert _git_state(direct, run_git) == before


F1_VERSION = value_hash([{"id": "f1", "name": "案内", "path": "f1.md"}, F1_BODY])


def test_normal_when_direct_commit_metadata_only(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """本文の直コミットを断る種類のメタデータだけを直コミットする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(config=metadata_only_config(), files=METADATA_ONLY_FILES)
    env = make_server(direct.spec)
    operation = {
        "op": "update",
        "id": "f1",
        "expected_version": F1_VERSION,
        "set": {"description": "変えた案内", "tags": ["topic:a"]},
    }
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit={"message": "docs: files を更新する"},
    )
    # 検証
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=", remote_after).split()
    assert not result.is_error, result.text
    assert result.data["applied"] is True
    assert dig(result.data, "results", 0, "status") == "updated"
    assert dig(result.data, "commit", "sha") == remote_after
    assert changed == ["files/index.yaml"]
    assert (direct.develop / "files" / "f1.md").read_text(encoding="utf-8") == F1_BODY


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(
            {"op": "update", "id": "f1", "expected_version": F1_VERSION, "set": {"@body": "x\n"}},
            id="set-body",
        ),
        pytest.param(
            {
                "op": "update",
                "id": "f1",
                "expected_version": F1_VERSION,
                "text_edits": [{"field": "@body", "old": "メモ 1", "new": "メモ X"}],
            },
            id="text-edits-body",
        ),
        pytest.param(
            {
                "op": "rename",
                "id": "f1",
                "expected_version": F1_VERSION,
                "new_path": "files/f2.md",
            },
            id="rename-new-path",
        ),
        pytest.param(
            {
                "op": "rename",
                "id": "n1",
                "expected_version": content_hash("id: n1\nname: メモ 1\n"),
                "new_id": "n9",
            },
            id="rename-referrer",
        ),
        pytest.param(
            {
                "op": "replace_text",
                "filter": {"field": "id", "op": "eq", "values": ["f1"]},
                "old": "メモ 1",
                "new": "メモ X",
            },
            id="replace-text",
        ),
    ],
)
def test_error_when_direct_commit_body_not_allowed(
    operation: YamlObject,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """本文の直コミットを断る種類の本文が変わる（異常系）。"""
    # 準備
    direct = make_direct_commit_source(config=metadata_only_config(), files=METADATA_ONLY_FILES)
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit={"message": "docs: files を更新する"},
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "種類 files は本文の直コミットを断っている" in result.text
    assert "index: 0" in result.text
    assert "doc: f1" in result.text
    assert _git_state(direct, run_git) == before
    assert (direct.develop / "files" / "f1.md").read_text(encoding="utf-8") == F1_BODY
    assert (direct.develop / "files" / "index.yaml").read_text(encoding="utf-8") == FILES_INDEX


def test_error_when_direct_commit_rewrites_other_kind(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットで許可していない種類の文書が書き換わる（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files={
            "notes/n1.yaml": "id: n1\nname: メモ 1\n",
            "rules/r1.yaml": "id: r1\nname: 規約 1\nrelated:\n  - to: n1\n    type: references\n",
        }
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    version = _version(direct.develop / "notes" / "n1.yaml")
    operation = {"op": "rename", "id": "n1", "expected_version": version, "new_id": "n2"}
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "rule は直コミットを許可していない種類です" in result.text
    assert "r1" in result.text
    assert _git_state(direct, run_git) == before


@pytest.mark.parametrize(
    ("parts", "kind"),
    [
        pytest.param(("gh", "p_", "A1b2C3d4" * 4, "E5f6"), "github-token", id="github-token"),
        pytest.param(("連絡先 user", "@", "example.com"), "email-address", id="email-address"),
    ],
)
def test_error_when_direct_commit_contains_secret(
    parts: tuple[str, ...],
    kind: str,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットで秘密の値を含む（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    value = "".join(parts)
    operation = {
        "op": "create",
        "kind": "note",
        "data": {"id": "n1", "name": "メモ 1", "description": value},
    }
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "description" in result.text
    assert f"秘密の値（{kind}）を含む" in result.text
    assert value not in result.text
    assert value not in str(result.structured)
    assert _git_state(direct, run_git) == before


def _elsewhere(direct: DirectCommitSource, tmp_path: Path) -> Path:
    """手元の作業場所でない空のフォルダ。"""
    path = tmp_path / "elsewhere"
    path.mkdir(exist_ok=True)
    return path


def _clone_folder(direct: DirectCommitSource, _tmp_path: Path) -> Path:
    """sample のフォルダ（scope.write に該当する）。"""
    return direct.folder


def _local_folder(direct: DirectCommitSource, _tmp_path: Path) -> Path:
    """手元の作業場所。"""
    return direct.local


@pytest.mark.parametrize(
    ("cwd_of", "kind_globs"),
    [
        pytest.param(_elsewhere, None, id="other-folder"),
        pytest.param(_clone_folder, None, id="scope-write"),
        pytest.param(_local_folder, {"note": [Path("/another")]}, id="kind-glob"),
    ],
)
def test_error_when_direct_commit_not_permitted(
    cwd_of: Callable[[DirectCommitSource, Path], Path],
    kind_globs: dict[str, list[Path]] | None,
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットを呼べる作業場所に該当しない（異常系）。"""
    # 準備
    direct = make_direct_commit_source(direct_commit_kinds=kind_globs)
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(cwd_of(direct, tmp_path)),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "DirectCommitNotPermittedError" in result.text
    assert "sample の直コミットはできません" in result.text
    assert "note" in result.text
    assert _git_state(direct, run_git) == before


def test_error_when_branch_not_allowed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """上書きできないブランチ（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        config=direct_commit_config(branches=("data",)), extra_branches=("data",)
    )
    env = make_server(direct.spec)
    refs = run_git(direct.bare, "for-each-ref")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit={**NOTE_COMMIT, "branch": "master"},
    )
    # 検証
    assert result.is_error
    assert "BranchNotAllowedError" in result.text
    assert "master" in result.text
    assert "develop, data" in result.text
    assert run_git(direct.bare, "for-each-ref") == refs
    assert run_git(direct.develop, "status", "--porcelain").strip() == ""


def test_error_when_commit_worktree_not_found(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """コミットするブランチのワークツリーが無い（異常系）。"""
    # 準備
    direct = make_direct_commit_source(config=direct_commit_config(branch="main"))
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    clone_status = run_git(direct.folder, "status", "--porcelain")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "CommitWorktreeNotFoundError" in result.text
    assert "main を指すワークツリーがありません" in result.text
    assert _git_state(direct, run_git) == before
    assert run_git(direct.folder, "status", "--porcelain") == clone_status


def test_error_when_unpushed_commits(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    commit_all: Callable[..., str],
) -> None:
    """直コミットで未プッシュのコミットがある（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    remote = run_git(direct.bare, "rev-parse", "develop").strip()
    local = commit_all(direct.develop, {"memo.txt": "未プッシュ\n"})
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "UnpushedCommitsError" in result.text
    assert "先行 1" in result.text
    assert run_git(direct.bare, "rev-parse", "develop").strip() == remote
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == local
    assert not (direct.develop / "notes" / "n1.yaml").exists()


def test_error_when_uncommitted_changes(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットで書き込むファイルに未コミットの変更がある（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files={"notes/n1.yaml": "id: n1\nname: メモ 1\n"})
    env = make_server(direct.spec)
    remote = run_git(direct.bare, "rev-parse", "develop").strip()
    note = direct.develop / "notes" / "n1.yaml"
    note.write_text("id: n1\nname: 書きかけ\n", encoding="utf-8")
    operation = _update("n1", _version(note), set={"name": "直コミット"})
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[operation],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "UncommittedChangesError" in result.text
    assert "notes/n1.yaml" in result.text
    assert run_git(direct.bare, "rev-parse", "develop").strip() == remote
    assert note.read_text(encoding="utf-8") == "id: n1\nname: 書きかけ\n"


def test_error_when_fetch_failed(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """リモートから取得できない（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    run_git(direct.folder, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    head = run_git(direct.develop, "rev-parse", "HEAD").strip()
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "FetchFailedError" in result.text
    assert "missing.git" in result.text
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == head
    assert not (direct.develop / "notes" / "n1.yaml").exists()


def test_error_when_push_rejected(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    install_hook: Callable[..., None],
) -> None:
    """プッシュが 2 回断られる（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    install_hook(direct.bare, "pre-receive", "echo 'denied by policy' >&2\nexit 1")
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "PushRejectedError" in result.text
    assert "denied by policy" in result.text
    assert _git_state(direct, run_git) == before
    assert not (direct.develop / "generated" / "notes.txt").exists()


def test_error_when_push_failed(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """プッシュで通信に失敗する（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    run_git(direct.folder, "remote", "set-url", "--push", "origin", str(tmp_path / "missing.git"))
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "PushFailedError" in result.text
    assert "missing.git" in result.text
    assert _git_state(direct, run_git) == before
    assert not (direct.develop / "notes" / "n1.yaml").exists()


def _not_atomic(_direct: DirectCommitSource) -> YamlObject:
    """atomic: false の引数。"""
    return {"atomic": False}


def _develop_worktree(direct: DirectCommitSource) -> YamlObject:
    """develop のワークツリーを指す worktree の引数。"""
    return {"worktree": str(direct.develop)}


@pytest.mark.parametrize(
    ("extra", "rule"),
    [
        pytest.param(_not_atomic, "atomic: true の書き込みだけで使用できます", id="not-atomic"),
        pytest.param(_develop_worktree, "commit と worktree は同時に指定できません", id="worktree"),
    ],
)
def test_error_when_direct_commit_invalid_arguments(
    extra: Callable[[DirectCommitSource], YamlObject],
    rule: str,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットの引数の組み合わせの誤り（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
        **extra(direct),
    )
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert rule in result.text
    assert _git_state(direct, run_git) == before


def test_error_when_direct_commit_generator_failed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """直コミットで生成が失敗する（異常系）。"""
    # 準備
    direct = make_direct_commit_source(list_script=FAILING_SCRIPT)
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[NOTE_CREATE],
        commit=NOTE_COMMIT,
    )
    # 検証
    assert result.is_error
    assert "DirectCommitGeneratorError" in result.text
    assert "scripts/list.py" in result.text
    assert _git_state(direct, run_git) == before


SKIPPED_SCHEMA = (
    "type: object\n"
    "title: サンプル\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  notes:\n"
    "    type: object\n"
    "    additionalProperties: {type: string}\n"
    "  labels:\n"
    "    type: array\n"
    "    items: {type: string}\n"
)
SKIPPED_DOC = 'id: doc-1\nname: 文書 1\nnotes:\n  "mcp/server.py の補足": 補足\nlabels: [a]\n'


def test_normal_when_operation_skipped(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """何もしなかった unset・remove_from を results[].skipped に返却し、. を含むキーを # の項目のパスで削除する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{"schemas/sample.schema.yaml": SKIPPED_SCHEMA, "docs/doc-1.yaml": SKIPPED_DOC}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    path = worktree / "docs" / "doc-1.yaml"
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}

    def _call(**operation: object) -> ToolResult:
        return env.call(
            "write_docs", operations=[_update("doc-1", _version(path), **operation)], **arguments
        )

    # 実行
    first = _call(
        unset=["notes.mcp/server.py の補足", "notes.nonexistent"],
        remove_from={"labels": ["a", "z"], "missing": ["x"]},
    )
    after_first = load_yaml(path.read_text(encoding="utf-8"))
    second = _call(unset=["#notes[mcp/server.py の補足]"])
    after_second = load_yaml(path.read_text(encoding="utf-8"))
    # 検証
    assert [dig(item, "status") for item in as_yaml_list(dig(first.data, "results"))] == ["updated"]
    assert after_first["labels"] == []
    assert after_first["notes"] == {"mcp/server.py の補足": "補足"}
    assert dig(first.data, "results", 0, "skipped") == [
        {"path": "unset.notes.mcp/server.py の補足", "reason": "項目がありません"},
        {"path": "unset.notes.nonexistent", "reason": "項目がありません"},
        {"path": "remove_from.labels", "reason": "z の要素がありません"},
        {"path": "remove_from.missing", "reason": "項目がありません"},
    ]
    assert [dig(item, "status") for item in as_yaml_list(dig(second.data, "results"))] == [
        "updated"
    ]
    assert "notes" not in after_second or "mcp/server.py の補足" not in as_yaml_list(
        dig(after_second, "notes")
    )
    assert "skipped" not in contents(dig(second.data, "results", 0))


def test_error_when_sqlite_kind_written(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """SQLite の表の行の種類への操作を含む呼び出しを、そのほかの操作も書き込まずに断る（異常系）。"""
    from tests.integration.server.conftest import sqlite_files, write_notes_db

    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree, sqlite_files())
    db = write_notes_db(source.folder)
    db_before = db.read_bytes()
    first = worktree / "docs" / "doc-1.yaml"
    first_before = first.read_text(encoding="utf-8")
    operations = [
        _update("doc-1", _version(first), set={"name": "新しい名前"}),
        _update("n1", "000000", set={"title": "書き換え"}),
        {"op": "create", "kind": "notes_db", "data": {"id": "n9", "title": "追加"}},
    ]
    cwd = str(source.folder)
    # 実行
    atomic = env.call("write_docs", cwd=cwd, worktree=str(worktree), operations=operations)
    first_after_atomic = first.read_text(encoding="utf-8")
    not_atomic = env.call(
        "write_docs", cwd=cwd, worktree=str(worktree), operations=operations, atomic=False
    )
    replaced = env.call(
        "write_docs",
        cwd=cwd,
        worktree=str(worktree),
        operations=[
            {
                "op": "replace_text",
                "filter": {"field": "id", "op": "eq", "values": ["doc-2", "n1"]},
                "old": "1",
                "new": "一",
            }
        ],
    )
    # 検証
    assert atomic.is_error is True
    assert atomic.text.startswith("ReadOnlyKindError")
    assert "operations[1]" in atomic.text
    assert "operations[2]" in atomic.text
    assert "notes_db" in atomic.text
    assert first_after_atomic == first_before
    results = as_yaml_list(not_atomic.data["results"])
    assert not_atomic.data["applied"] is True
    assert [dig(item, "status") for item in results] == ["updated", "failed", "failed"]
    assert "notes_db" in contents(dig(results, 1, "errors", 0, "rule"))
    assert "notes_db" in contents(dig(results, 2, "errors", 0, "rule"))
    assert load_yaml(first.read_text(encoding="utf-8"))["name"] == "新しい名前"
    assert "n1" not in [item.get("id") for item in objects(replaced.data.get("results", []))]
    assert db.read_bytes() == db_before


def _slow_generator_files(
    sample_file_set: Callable[..., dict[str, str]], wait_sec: int
) -> dict[str, str]:
    """書き込んだ後に `wait_sec` 秒待つ生成のスクリプト `slow` を持つ配信元のファイル一式。"""
    config = (
        "name: sample\n"
        "default_ref: develop\n"
        "documents:\n"
        "  - id: sample\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    after_write: [slow]\n"
        "generators:\n"
        "  - id: slow\n"
        "    run: [python3, scripts/slow.py]\n"
    )
    script = f"import time\ntime.sleep({wait_sec})\n"
    return sample_file_set(**{"project-index.yaml": config, "scripts/slow.py": script})


def _timed_call(env: ServerEnv, name: str, **arguments: object) -> tuple[ToolResult, float]:
    """ツールを呼び、結果と送信してから返却されるまでの秒数を返す。"""
    started = time.monotonic()
    result = env.call(name, **arguments)
    return result, time.monotonic() - started


def test_error_when_source_lock_wait_exceeds_deadline(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """同じ配信元の先の書き込みが排他を握ったままで、後から来た書き込みの期限を過ぎたら、後から来た書き込みは時間切れを返却する（異常系）。"""
    # 準備
    source = make_source("sample", _slow_generator_files(sample_file_set, 4))
    worktree = add_worktree(source.folder, "x")
    env = make_server(source, settings_extra="timeouts: {docs_mcp_write_deadline_sec: 2}\n")
    doc_1 = worktree / "docs" / "doc-1.yaml"
    doc_2 = worktree / "docs" / "doc-2.yaml"
    doc_2_before = doc_2.read_text(encoding="utf-8")
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    with ThreadPoolExecutor(max_workers=2) as pool:
        call_a = pool.submit(
            _timed_call,
            env,
            "write_docs",
            operations=[_update("doc-1", _version(doc_1), set={"name": "A の名前"})],
            **common,
        )
        # A が排他を握り、生成のスクリプトを実行し始めるまで待つ
        wait_for(lambda: "A の名前" in doc_1.read_text(encoding="utf-8"), "A が書き込まなかった")
        call_b = pool.submit(
            _timed_call,
            env,
            "write_docs",
            operations=[_update("doc-2", _version(doc_2), set={"name": "B の名前"})],
            **common,
        )
        result_b, elapsed_b = call_b.result(timeout=30)
        result_a, _elapsed_a = call_a.result(timeout=30)
    # 検証
    assert result_b.is_error is True
    assert result_b.text.startswith("WriteDeadlineExceededError: 書き込みの期限")
    assert "ファイルを書き換えずに止めました" in result_b.text
    assert elapsed_b < 3
    assert not result_a.is_error
    assert dig(result_a.data, "applied") is True
    assert "A の名前" in doc_1.read_text(encoding="utf-8")
    assert doc_2.read_text(encoding="utf-8") == doc_2_before


def test_error_when_source_lock_waiters_exceed_execution_slots(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """同じ配信元の排他を待つ書き込みが実行スロットの本数を超えても、ほかの配信元への書き込みと検索は待たずに返却する（異常系）。"""
    # 準備
    source = make_source("sample", _slow_generator_files(sample_file_set, 4))
    other = make_source(
        "sample2", sample_file_set(**{"project-index.yaml": sample_config_text(name="sample2")})
    )
    worktree = add_worktree(source.folder, "x")
    other_worktree = add_worktree(other.folder, "x")
    env = make_server(source, other, settings_extra="timeouts: {docs_mcp_write_deadline_sec: 2}\n")
    doc_1 = worktree / "docs" / "doc-1.yaml"
    doc_2 = worktree / "docs" / "doc-2.yaml"
    doc_2_before = doc_2.read_text(encoding="utf-8")
    other_doc = other_worktree / "docs" / "doc-1.yaml"
    sample = {"cwd": str(source.folder), "worktree": str(worktree)}
    sample2 = {"cwd": str(other.folder), "worktree": str(other_worktree)}
    waiters = DOCS_WORKERS + 1
    # 実行
    with ThreadPoolExecutor(max_workers=waiters + 3) as pool:
        call_a = pool.submit(
            _timed_call,
            env,
            "write_docs",
            operations=[_update("doc-1", _version(doc_1), set={"name": "A の名前"})],
            **sample,
        )
        # A が排他を握り、生成のスクリプトを実行し始めるまで待つ
        wait_for(lambda: "A の名前" in doc_1.read_text(encoding="utf-8"), "A が書き込まなかった")
        calls_w = [
            pool.submit(
                _timed_call,
                env,
                "write_docs",
                operations=[_update("doc-2", _version(doc_2), set={"name": "W の名前"})],
                **sample,
            )
            for _ in range(waiters)
        ]
        time.sleep(0.2)
        call_c = pool.submit(
            _timed_call,
            env,
            "write_docs",
            operations=[_update("doc-1", _version(other_doc), set={"name": "C の名前"})],
            **sample2,
        )
        call_d = pool.submit(
            _timed_call,
            env,
            "search_docs",
            filter={"field": "id", "op": "eq", "values": ["doc-1"]},
            format="json",
            **sample2,
        )
        result_c, elapsed_c = call_c.result(timeout=30)
        result_d, elapsed_d = call_d.result(timeout=30)
        results_w = [call.result(timeout=30) for call in calls_w]
        call_a.result(timeout=30)
    # 検証
    assert not result_c.is_error
    assert dig(result_c.data, "applied") is True
    assert elapsed_c < 1
    assert not result_d.is_error
    assert elapsed_d < 1
    assert all(result.is_error for result, _ in results_w)
    assert all(
        result.text.startswith("WriteDeadlineExceededError: 書き込みの期限")
        for result, _ in results_w
    )
    assert all(elapsed < 3 for _, elapsed in results_w)
    assert doc_2.read_text(encoding="utf-8") == doc_2_before


FLOW_DOC = (
    'id: doc-1\nname: 文書 1\nitems: [{title: 導入, note: "2,000 円"}]\n'
    "parts: [{title: 導入}]\nweight: 1\n"
)


def test_normal_when_flow_style_preserved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """書き換えた文書の、変更していない項目のフロー形式のコレクションを元の記載方法のまま書き出す（正常系）。"""
    # 準備
    files = sample_file_set(**{"docs/doc-1.yaml": FLOW_DOC})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"weight": 2})],
    )
    # 検証
    assert not result.is_error
    assert target.read_text(encoding="utf-8") == FLOW_DOC.replace("weight: 1", "weight: 2")
    assert dig(result.data, "results", 0, "diff") == "- weight: 1\n+ weight: 2"


# キーの名前を制限しない辞書の項目 `extra` を持つスキーマ
AMBIGUOUS_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  extra: {type: object, additionalProperties: {type: string}}\n"
)


def _load_yaml11(path: Path) -> YamlObject:
    """文書のファイルを YAML 1.1 の規則で読む。"""
    yaml = YAML(typ="safe", pure=True)
    return cast("YamlObject", yaml.load(f"%YAML 1.1\n---\n{path.read_text(encoding='utf-8')}"))


def test_normal_when_yaml11_ambiguous_strings_quoted(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """書き込んだ文字列のうち、YAML 1.1 で数や真偽値になるものに引用符を付けて書き出す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": AMBIGUOUS_SCHEMA,
            "docs/doc-1.yaml": "id: doc-1\nname: 文書 1\nslot: {start: 7:02}\nitems:\n  - 導入\n",
            "docs/doc-2.yaml": "id: doc-2\nname: 文書 2\nclock: 旧時刻\n",
        }
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    docs = worktree / "docs"
    extra = {
        "a": "7:02",
        "b": "12:30:45",
        "c": "1:2.5",
        "d": "on",
        "e": "No",
        "f": "y",
        "g": "99:99",
        "h": "導入",
        "on": "x",
    }
    data = {"id": "doc-3", "name": "文書 3", "extra": extra}
    # 実行
    created = env.call(
        "write_docs",
        **common,
        operations=[{"op": "create", "kind": "sample", "id": "doc-3", "data": data}],
    )
    updated = env.call(
        "write_docs",
        **common,
        operations=[
            _update(
                "doc-1",
                _version(docs / "doc-1.yaml"),
                set={"slot": {"start": "7:02"}},
                add_to={"items": ["23:05"]},
            )
        ],
    )
    replaced = env.call(
        "write_docs",
        **common,
        operations=[
            {
                "op": "replace_text",
                "filter": {"field": "id", "op": "eq", "values": ["doc-2"]},
                "old": "旧時刻",
                "new": "7:02",
            }
        ],
    )
    # 検証
    assert dig(created.data, "results", 0, "status") == "created"
    assert (docs / "doc-3.yaml").read_text(encoding="utf-8") == (
        "id: doc-3\nname: 文書 3\nextra:\n"
        "  a: '7:02'\n  b: '12:30:45'\n  c: '1:2.5'\n  d: 'on'\n  e: 'No'\n  f: 'y'\n"
        "  g: 99:99\n  h: 導入\n  'on': x\n"
    )
    assert _load_yaml11(docs / "doc-3.yaml") == data
    assert dig(updated.data, "results", 0, "status") == "updated"
    updated_doc = _load_yaml11(docs / "doc-1.yaml")
    assert "start: '7:02'" in (docs / "doc-1.yaml").read_text(encoding="utf-8")
    assert "  - '23:05'\n" in (docs / "doc-1.yaml").read_text(encoding="utf-8")
    assert updated_doc["slot"] == {"start": "7:02"}
    assert updated_doc["items"] == ["導入", "23:05"]
    assert dig(replaced.data, "results", 0, "status") == "updated"
    assert (docs / "doc-2.yaml").read_text(encoding="utf-8") == (
        "id: doc-2\nname: 文書 2\nclock: '7:02'\n"
    )
    assert _load_yaml11(docs / "doc-2.yaml")["clock"] == "7:02"


# YAML 1.1 で数や真偽値になる引用符なしの文字列を、値・キー・フロー形式に持つ文書
AMBIGUOUS_DOC = "id: doc-1\nname: 文書 1\nclock: 7:02\non: x\nslot: {start: 7:02}\nweight: 1\n"


def test_normal_when_unchanged_plain_strings_preserved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """YAML 1.1 で数や真偽値になる引用符なしの文字列を、変更していない項目では元のまま残す（正常系）。"""
    # 準備
    files = sample_file_set(**{"docs/doc-1.yaml": AMBIGUOUS_DOC})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(target), set={"weight": 2})],
    )
    # 検証
    assert not result.is_error
    assert target.read_text(encoding="utf-8") == AMBIGUOUS_DOC.replace("weight: 1", "weight: 2")
    assert dig(result.data, "results", 0, "diff") == "- weight: 1\n+ weight: 2"


SPLIT_FLOW_DOC = (
    "id: doc-1\nname: 文書 1\nitems: [{title: 導入, note: 母が 2,000 万円を失った}]\nweight: 1\n"
)


def test_error_when_flow_mapping_entry_without_value(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """フロー形式のマッピングの中で値の無いキーに分かれた箇所があれば、変更していない項目でも何も書かない（異常系）。"""
    # 準備
    files = sample_file_set(**{"docs/doc-1.yaml": SPLIT_FLOW_DOC})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    first = worktree / "docs" / "doc-1.yaml"
    second = worktree / "docs" / "doc-2.yaml"
    second_before = second.read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-2", _version(second), set={"name": "通る"}),
            _update("doc-1", _version(first), set={"weight": 2}),
        ],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[1].items[0].000 万円を失った" in result.text
    assert "フロー形式のマッピングの中で、引用符なしの文字列が `,` で分かれています" in result.text
    assert "直前のエントリの値を `,` の後ろまで含めて引用符で囲む" in result.text
    assert first.read_text(encoding="utf-8") == SPLIT_FLOW_DOC
    assert second.read_text(encoding="utf-8") == second_before
    # 続けて分かれた値を引用符で囲むよう直接編集すると、同じ更新が書き込まれる
    fixed = SPLIT_FLOW_DOC.replace("母が 2,000 万円を失った", '"母が 2,000 万円を失った"')
    first.write_text(fixed, encoding="utf-8")
    retried = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_update("doc-1", _version(first), set={"weight": 2})],
    )
    assert not retried.is_error
    assert dig(retried.data, "results", 0, "status") == "updated"


def test_error_when_flow_mapping_split_key_remains(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """同じマッピングの別のキーを変えても、元の文字列で見つけた分かれたキーが残るので何も書かない（異常系）。"""
    # 準備
    files = sample_file_set(**{"docs/doc-1.yaml": SPLIT_FLOW_DOC})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _update("doc-1", _version(target), set={"items[0].note": "母が 2,000 万円を失った"})
        ],
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0].items[0].000 万円を失った" in result.text
    assert target.read_text(encoding="utf-8") == SPLIT_FLOW_DOC


# 文書 1 の全項目を持ち、引用符の無い日付・行末のコメント・単一引用符の値・今のファイルと違うキーの順を含む本文
CONTENT_DOC_1 = (
    "name: '文書 1: 本文で置き換え'  # 単一引用符の値\n"
    "id: doc-1\n"
    "description: 本文の文字列\n"
    "last_reviewed: 2026-11-03\n"
    "tags: [a]\n"
)
# 3 行目の値に `: ` を 2 つ持つ、YAML として読み込めない本文
UNPARSEABLE_CONTENT = "id: doc-1\nname: 文書 1\nsummary: b: c\n"


def test_normal_when_replace_content(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """YAML の本文の文字列で置き換える（正常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    target = worktree / "docs" / "doc-1.yaml"
    operation = {
        "op": "replace",
        "id": "doc-1",
        "expected_version": _version(target),
        "content": CONTENT_DOC_1,
    }
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[operation]
    )
    # 検証
    item = dig(result.data, "results", 0)
    assert not result.is_error, result.text
    assert dig(item, "status") == "replaced"
    assert dig(item, "version")
    assert dig(item, "diff")
    assert target.read_text(encoding="utf-8") == CONTENT_DOC_1
    assert load_yaml(target.read_text(encoding="utf-8"))["last_reviewed"] == datetime.date(
        2026, 11, 3
    )


def test_error_when_replace_content_unparseable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """YAML として読み込めない本文の文字列を断る（異常系）。"""
    # 準備
    source, env, worktree = _setup(make_source, make_server, add_worktree)
    target = worktree / "docs" / "doc-1.yaml"
    before = target.read_text(encoding="utf-8")
    operation = {
        "op": "replace",
        "id": "doc-1",
        "expected_version": _version(target),
        "content": UNPARSEABLE_CONTENT,
    }
    # 実行
    result = env.call(
        "write_docs", cwd=str(source.folder), worktree=str(worktree), operations=[operation]
    )
    # 検証
    assert result.is_error
    assert "ValidationFailedError" in result.text
    assert "operations[0].content" in result.text
    assert "3 行目 11 列目" in result.text
    assert target.read_text(encoding="utf-8") == before


def test_error_when_replace_content_invalid_argument(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """本文の文字列を受けない組み合わせと文書を断る（異常系）。"""
    # 準備
    files = _notes_files(sample_file_set, sample_config_text)
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    target = worktree / "docs" / "doc-1.yaml"
    notes = worktree / "notes" / "index.yaml"
    before = (target.read_text(encoding="utf-8"), notes.read_text(encoding="utf-8"))
    version = _version(target)
    note_version = value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1])
    content = "id: doc-1\nname: 文書 1\n"
    operations = [
        {"op": "replace", "id": "doc-1", "expected_version": version, "data": {"id": "doc-1"}}
        | {"content": content},
        {"op": "replace", "id": "doc-1", "expected_version": version},
        _update("doc-1", version, content=content),
        {"op": "replace", "id": "n1", "expected_version": note_version, "content": "id: n1\n"},
    ]
    arguments = {"cwd": str(source.folder), "worktree": str(worktree)}
    # 実行
    results = [
        env.call("write_docs", operations=[operation], **arguments) for operation in operations
    ]
    # 検証
    assert [result.is_error for result in results] == [True] * 4
    assert ["InvalidArgumentError" in result.text for result in results] == [
        True,
        True,
        False,
        True,
    ]
    assert "operations[0].content" in results[0].text
    assert "operations[0].data" in results[1].text
    assert "update.content" in results[2].text
    assert "Extra inputs are not permitted" in results[2].text
    assert "records" in results[3].text
    assert (target.read_text(encoding="utf-8"), notes.read_text(encoding="utf-8")) == before


def test_normal_when_worktree_not_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """一度も読み込んでいないワークツリーへ、保存した解析結果を使用して書き込み、書き込んだ文書の解析結果を登録する（正常系）。"""
    # 準備
    source = make_source("sample")
    x = add_worktree(source.folder, "x")
    y = add_worktree(source.folder, "y")
    env = make_server(source)
    env.wait_background()
    arguments = {
        "cwd": str(source.folder),
        "filter": {"field": "id", "op": "eq", "values": ["doc-1"]},
        "view": "full",
        "format": "json",
    }
    in_x = env.call("search_docs", worktree=str(x), **arguments)
    version = str(dig(in_x.data, "items", 0, "values", "version"))
    x_text = (x / "docs" / "doc-1.yaml").read_text(encoding="utf-8")
    caplog.set_level(logging.INFO)
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(y),
        operations=[_update("doc-1", version, set={"name": "新規の名前"})],
    )
    writing = loaded_counts(caplog, path=str(y))
    caplog.clear()
    found = env.call("search_docs", worktree=str(y), **arguments)
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert (
        load_yaml((y / "docs" / "doc-1.yaml").read_text(encoding="utf-8"))["name"] == "新規の名前"
    )
    assert writing.rows >= 1
    assert writing.parsed == 0
    assert dig(found.data, "items", 0, "values", "name") == "新規の名前"
    assert dig(found.data, "items", 0, "values", "version") == dig(
        result.data, "results", 0, "version"
    )
    assert loaded_counts(caplog, path=str(y)).parsed == 0
    assert (x / "docs" / "doc-1.yaml").read_text(encoding="utf-8") == x_text


def test_normal_when_parse_result_not_registered(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """保存先のロックを取得できなくても書き込みは成功し、次の検索が書き込んだ内容を返却する（正常系）。"""
    # 準備
    source = make_source("sample")
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    env.wait_background()
    arguments = {
        "cwd": str(source.folder),
        "worktree": str(worktree),
        "filter": {"field": "id", "op": "eq", "values": ["doc-1"]},
        "view": "full",
        "format": "json",
    }
    env.call("search_docs", **arguments)
    target = worktree / "docs" / "doc-1.yaml"
    caplog.set_level(logging.INFO)
    # 実行
    with lock_parse_store(env.state_dir):
        result = env.call(
            "write_docs",
            cwd=str(source.folder),
            worktree=str(worktree),
            operations=[_update("doc-1", _version(target), set={"name": "新規の名前"})],
        )
    logs = store_logs(caplog, "解析結果を保存できない")
    found = env.call("search_docs", **arguments)
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert load_yaml(target.read_text(encoding="utf-8"))["name"] == "新規の名前"
    assert [level for level, _ in logs] == [logging.WARNING]
    assert dig(found.data, "items", 0, "values", "name") == "新規の名前"
    assert dig(found.data, "items", 0, "values", "version") == dig(
        result.data, "results", 0, "version"
    )


# 起動のたびに、改名前の ID の環境変数の値（無ければ `unset`）と標準入力の文書の ID を {log} に 1 行で追記する処理。
# 後に続く処理が `violations` に違反を入れる
RENAMED_BATCH_HEAD = """\
import json, os, pathlib, sys
items = json.loads(sys.stdin.read())
renamed = os.environ.get("PROJECT_INDEX_RENAMED_IDS", "unset")
with open({log!r}, "a", encoding="utf-8") as file:
    file.write(json.dumps({{"renamed": renamed, "ids": [item["id"] for item in items]}}) + "\\n")
files = {{path.stem: path.read_text(encoding="utf-8") for path in pathlib.Path("docs").glob("*.yaml")}}
others = {{key: text for key, text in files.items() if key not in renamed.split("\\n")}}
violations = []
"""
# 作業ツリーの文書（改名前の文書を除く）と `aliases` の行が同じ文書を違反にする処理
SAME_ALIAS_CHECK = """\
def aliases(text):
    return [line for line in text.splitlines() if line.startswith("aliases:")]
for index, item in enumerate(items):
    used = [line for key, text in others.items() if key != item["id"] for line in aliases(text)]
    if any(line in used for line in aliases(item["body"])):
        violations.append({"index": index, "path": "aliases", "rule": "別名が重なる"})
"""
# 名前が `NG` の文書を違反にする処理
NG_NAME_CHECK = """\
for index, item in enumerate(items):
    if "name: NG" in item["body"].splitlines():
        violations.append({"index": index, "path": "name", "rule": "NG は使用できない"})
"""
# 作業ツリーの文書（改名前の文書を除く）にも標準入力にも無い文書への参照を違反にする処理
MISSING_REF_CHECK = """\
import re
known = {*others, *(item["id"] for item in items)}
for index, item in enumerate(items):
    if any(to not in known for to in re.findall(r"to: (\\S+)", item["body"])):
        violations.append({"index": index, "path": "related[0].to", "rule": "参照先が無い"})
"""


def _renamed_batch_script(log: Path, check: str = "") -> str:
    """改名前の ID と標準入力の文書の ID を `log` に追記してから、`check` の違反を出す検査のスクリプト。"""
    return RENAMED_BATCH_HEAD.format(log=str(log)) + check + "print(json.dumps(violations))\n"


def _batch_runs(log: Path) -> list[YamlObject]:
    """`_renamed_batch_script` の起動ごとの記録を返す。"""
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_normal_when_renamed_ids_given(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """`rename` の改名前の ID を環境変数で受け取った検査が、改名前の文書を照合の相手から除外する（正常系）。"""
    # 準備
    alias_log = tmp_path / "alias.log"
    single_log = tmp_path / "single.log"
    files = _batch_validator_files(
        sample_file_set,
        {
            "alias": _renamed_batch_script(alias_log, SAME_ALIAS_CHECK),
            "single": "import os\n"
            + _counting_script(single_log, "os.environ.get('PROJECT_INDEX_RENAMED_IDS', 'unset')"),
        },
        batch_id="alias",
    )
    files["docs/doc-2.yaml"] = "id: doc-2\nname: 文書 2\naliases: [second]\n"
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    docs = worktree / "docs"
    # 実行
    renamed = env.call(
        "write_docs",
        **common,
        operations=[
            _rename("doc-2", _version(docs / "doc-2.yaml"), new_id="doc-9"),
            _rename("doc-3", _version(docs / "doc-3.yaml"), new_id="doc-10"),
        ],
    )
    updated = env.call(
        "write_docs",
        **common,
        operations=[_update("doc-1", _version(docs / "doc-1.yaml"), set={"name": "新しい名前"})],
    )
    # 検証
    assert not renamed.is_error
    assert renamed.data["applied"] is True
    assert [dig(item, "status") for item in as_yaml_list(renamed.data["results"])] == [
        "renamed",
        "renamed",
    ]
    assert not updated.is_error
    assert _batch_runs(alias_log) == [
        {"renamed": "doc-2\ndoc-3", "ids": ["doc-9", "doc-10"]},
        {"renamed": "unset", "ids": ["doc-1"]},
    ]
    assert single_log.read_text(encoding="utf-8") == "unset\nunset\nunset\n"
    assert sorted(path.name for path in docs.iterdir()) == [
        "doc-1.yaml",
        "doc-10.yaml",
        "doc-9.yaml",
    ]


def test_normal_when_updated_then_renamed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """改名の前に書き換えた文書の改名前の要素を、検査の標準入力に残さない（正常系）。"""
    # 準備
    log = tmp_path / "batch.log"
    files = _batch_validator_files(sample_file_set, {"batch": _renamed_batch_script(log)})
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    docs = worktree / "docs"
    update = _update("doc-2", _version(docs / "doc-2.yaml"), set={"name": "新しい名前 2"})
    # `rename` に指定する、`update` の後のバージョンを取得する
    tried = env.call("write_docs", **common, operations=[update], dry_run=True)
    updated_version = str(dig(tried.data, "results", 0, "version"))
    log.unlink()
    # 実行
    result = env.call(
        "write_docs",
        **common,
        operations=[update, _rename("doc-2", updated_version, new_id="doc-9")],
    )
    # 検証
    assert not result.is_error
    assert result.data["applied"] is True
    assert _batch_runs(log) == [{"renamed": "doc-2", "ids": ["doc-9"]}]
    assert load_yaml((docs / "doc-9.yaml").read_text(encoding="utf-8"))["name"] == "新しい名前 2"
    assert not (docs / "doc-2.yaml").exists()


def test_normal_when_some_renames_failed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """成立しなかった改名と ID が変わらない改名を、改名前の ID に含めない（正常系）。"""
    # 準備
    log = tmp_path / "batch.log"
    files = _batch_validator_files(
        sample_file_set, {"batch": _renamed_batch_script(log, NG_NAME_CHECK)}
    )
    files["docs/doc-4.yaml"] = "id: doc-4\nname: NG\n"
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    docs = worktree / "docs"
    second_before = (docs / "doc-2.yaml").read_text(encoding="utf-8")
    fourth_before = (docs / "doc-4.yaml").read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _rename("doc-1", _version(docs / "doc-1.yaml"), new_id="doc-7"),
            _rename("doc-2", "000000", new_id="doc-6"),
            _rename("doc-3", _version(docs / "doc-3.yaml"), new_path="docs/moved-3.yaml"),
            _rename("doc-4", _version(docs / "doc-4.yaml"), new_id="doc-8"),
        ],
        atomic=False,
    )
    # 検証
    assert not result.is_error
    assert [run["renamed"] for run in _batch_runs(log)] == ["doc-1\ndoc-4", "doc-1"]
    assert [
        (dig(item, "index"), dig(item, "status")) for item in as_yaml_list(result.data["results"])
    ] == [(0, "renamed"), (1, "failed"), (2, "renamed"), (3, "failed")]
    assert (docs / "doc-2.yaml").read_text(encoding="utf-8") == second_before
    assert (docs / "doc-4.yaml").read_text(encoding="utf-8") == fourth_before


def test_error_when_reference_to_renamed_id_remains(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    tmp_path: Path,
) -> None:
    """検査が、改名前の ID を指す参照を参照切れの違反にする（異常系）。"""
    # 準備
    log = tmp_path / "refs.log"
    files = _batch_validator_files(
        sample_file_set, {"refs": _renamed_batch_script(log, MISSING_REF_CHECK)}, batch_id="refs"
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    docs = worktree / "docs"
    second_before = (docs / "doc-2.yaml").read_text(encoding="utf-8")
    third_before = (docs / "doc-3.yaml").read_text(encoding="utf-8")
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[
            _rename("doc-2", _version(docs / "doc-2.yaml"), new_id="doc-9"),
            _update(
                "doc-3",
                _version(docs / "doc-3.yaml"),
                set={"related": [{"to": "doc-2", "type": "references"}]},
            ),
        ],
    )
    # 検証
    assert result.is_error is True
    assert result.text.startswith("ValidationFailedError")
    assert "operations[1].related[0].to" in result.text
    assert "operations[0]" not in result.text
    assert result.text.count("refs: 参照先が無い") == 1
    assert (docs / "doc-2.yaml").read_text(encoding="utf-8") == second_before
    assert (docs / "doc-3.yaml").read_text(encoding="utf-8") == third_before
    assert not (docs / "doc-9.yaml").exists()


def test_normal_when_rename_with_sqlite_rows(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_doc_text: Callable[..., str],
) -> None:
    """SQLite の行を持つ配信元でも `rename` が成功し、YAML の参照元のみを書き換える（正常系）。"""
    # 準備
    related = [{"to": "doc-2", "type": "references"}]
    files = related_notes_files(
        **{"docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", related=related)}
    )
    source, env, worktree = _setup(make_source, make_server, add_worktree, files)
    db = write_related_notes_db(source.folder, "doc-2", "doc-9")
    db_before = db.read_bytes()
    worktree_db = worktree / "data" / "notes.db"
    docs = worktree / "docs"
    # 実行
    first = env.call(
        "write_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        operations=[_rename("doc-2", _version(docs / "doc-2.yaml"), new_id="doc-9")],
    )
    first_related = load_yaml((docs / "doc-1.yaml").read_text(encoding="utf-8"))["related"]
    # DB ファイルがワークツリーにもある状態で、worktree を省いて改名する
    worktree_db.parent.mkdir()
    shutil.copy(db, worktree_db)
    second = env.call(
        "write_docs",
        cwd=str(worktree),
        operations=[_rename("doc-9", _version(docs / "doc-9.yaml"), new_id="doc-10")],
    )
    note = env.call(
        "search_docs",
        cwd=str(worktree),
        filter={"field": "id", "op": "eq", "values": ["n1"]},
        view="full",
    )
    # 検証
    assert first.data["applied"] is True
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(first.data["results"])
    ] == [("doc-9", "renamed"), ("doc-1", "updated")]
    assert first_related == [{"to": "doc-9", "type": "references"}]
    assert second.data["applied"] is True
    assert [
        (dig(item, "id"), dig(item, "status")) for item in as_yaml_list(second.data["results"])
    ] == [("doc-10", "renamed"), ("doc-1", "updated")]
    assert load_yaml((docs / "doc-1.yaml").read_text(encoding="utf-8"))["related"] == [
        {"to": "doc-10", "type": "references"}
    ]
    assert (db.read_bytes(), worktree_db.read_bytes()) == (db_before, db_before)
    assert "to: doc-2\n" in note.text
    assert "to: doc-9\n" in note.text
    assert "to: doc-10" not in note.text


# ファイルで指定する文字列（CRLF の行と末尾の改行を含む本文・一部の文字列・全項目の本文）
FILE_BODY = "# 見出し\r\n本文の行\r\n\n末尾の行\n"
FILE_PART = "新しい\n一部"
FILE_CONTENT = "id: doc-2\nname: '文書 2: ファイルで置き換え'\ntags: [c]\n"
# 作業場所の外部のファイルが持つ、ほかに無い識別用の文字列
OUTSIDE_MARKER = "outside-marker-7f3a"


def _workplace_setup(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    tmp_path: Path,
    files: dict[str, str] | None = None,
) -> tuple[SourceSpec, ServerEnv, Path]:
    """配信元の外部のフォルダ work から書き込める sample を起動し、配信元・環境・work を返す。"""
    work = tmp_path / "work"
    (work / "drafts").mkdir(parents=True)
    source = make_source("sample", files)
    source.scope_write = [source.folder, work]
    return source, make_server(source), work


def _tree(folder: Path) -> dict[str, bytes]:
    """フォルダの全てのファイルの内容を、相対パスごとに返す（ワークツリーの場所を持つ `.git` を除く）。"""
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file() and path.name != ".git"
    }


def _text_operations(
    worktree: Path, body: object, part: object, content: object
) -> list[dict[str, object]]:
    """本文・一部・全項目の値を、文字列を受ける全ての引数に入れた操作を作る。"""
    docs = worktree / "docs"
    return [
        {"op": "create", "kind": "notes", "data": {"id": "n2", "path": "n2.md", "@body": body}},
        _update("n1", value_hash([{"id": "n1", "path": "n1.md"}, NOTE_1]), set={"@body": body}),
        _update(
            "doc-1",
            _version(docs / "doc-1.yaml"),
            set={"items": [{"key": "k1", "label": part}]},
            add_to={"tags": [part]},
            text_edits=[{"field": "description", "old": "1 件目", "new": part}],
        ),
        {
            "op": "replace",
            "id": "doc-2",
            "expected_version": _version(docs / "doc-2.yaml"),
            "content": content,
        },
    ]


def test_normal_when_text_from_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    tmp_path: Path,
) -> None:
    """ファイルで指定した文字列を、引数の文字列と同じ結果で書き込む（正常系）。"""
    # 準備
    files = _notes_files(sample_file_set, sample_config_text)
    source, env, work = _workplace_setup(make_source, make_server, tmp_path, files)
    x, y = add_worktree(source.folder, "x"), add_worktree(source.folder, "y")
    (work / "body.md").write_bytes(FILE_BODY.encode())
    (work / "drafts" / "part.txt").write_bytes(FILE_PART.encode())
    (work / "content.yaml").write_bytes(FILE_CONTENT.encode())
    from_file = _text_operations(
        x,
        {"@file": "body.md"},
        {"@file": "drafts/part.txt"},
        {"@file": str(work / "content.yaml")},
    )
    from_text = _text_operations(y, FILE_BODY, FILE_PART, FILE_CONTENT)
    common = {"cwd": str(work), "source": "sample"}
    x_before, work_before = _tree(x), _tree(work)
    # 実行
    tried = env.call("write_docs", **common, worktree=str(x), operations=from_file, dry_run=True)
    x_tried = _tree(x)
    by_file = env.call("write_docs", **common, worktree=str(x), operations=from_file)
    by_text = env.call("write_docs", **common, worktree=str(y), operations=from_text)
    # 検証
    assert not tried.is_error, tried.text
    assert tried.data["applied"] is False
    assert [bool(dig(item, "diff")) for item in objects(tried.data["results"])] == [True] * 4
    assert x_tried == x_before
    assert not by_file.is_error, by_file.text
    assert by_file.data["applied"] is True
    assert [dig(item, "status") for item in objects(by_file.data["results"])] == [
        "created",
        "updated",
        "updated",
        "replaced",
    ]
    assert by_file.data["results"] == by_text.data["results"]
    assert _tree(x) != x_before
    assert _tree(x) == _tree(y)
    assert (x / "docs" / "doc-2.yaml").read_bytes() == FILE_CONTENT.encode()
    assert _tree(work) == work_before


def test_normal_when_text_from_file_committed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    install_hook: Callable[..., None],
) -> None:
    """プッシュが 1 回断られる間にファイルが変わっても、呼び出した時点の内容を直コミットする（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    name_file = direct.local / "name.txt"
    name_file.write_text("呼び出した時点の名前", encoding="utf-8")
    marker = direct.bare / "rejected-once"
    install_hook(
        direct.bare,
        "pre-receive",
        f'if [ ! -f "{marker}" ]; then touch "{marker}"; printf "後の名前" > "{name_file}"; exit 1; fi\n'
        "exit 0",
    )
    # 実行
    result = env.call(
        "write_docs",
        cwd=str(direct.local),
        source="sample",
        operations=[
            {"op": "create", "kind": "note", "data": {"id": "n1", "name": {"@file": "name.txt"}}}
        ],
        commit=NOTE_COMMIT,
    )
    # 検証
    committed = load_yaml(run_git(direct.bare, "show", "develop:notes/n1.yaml"))
    assert not result.is_error, result.text
    assert result.data["applied"] is True
    assert dig(result.data, "commit", "retried") is True
    assert name_file.read_text(encoding="utf-8") == "後の名前"
    assert committed["name"] == "呼び出した時点の名前"


def test_error_when_text_file_unreadable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """許可しない場所のファイルと読み込めないファイルを、内容を返却せずに断る（異常系）。"""
    # 準備
    source, env, work = _workplace_setup(make_source, make_server, tmp_path)
    worktree = add_worktree(source.folder, "x")
    secret = tmp_path / "secret.txt"
    secret.write_text(OUTSIDE_MARKER, encoding="utf-8")
    (work / "link.txt").symlink_to(secret)
    (work / "latin1.txt").write_bytes(b"\xe9t\xe9")
    (work / "large.txt").write_bytes(b"a" * 3_145_729)
    paths = [
        "../secret.txt",
        str(secret),
        "link.txt",
        "missing.txt",
        "drafts",
        "latin1.txt",
        "large.txt",
    ]
    doc_1 = _update("doc-1", _version(worktree / "docs" / "doc-1.yaml"), set={"name": "合格"})
    doc_2_version = _version(worktree / "docs" / "doc-2.yaml")
    before = _tree(worktree)
    # 実行
    results = [
        env.call(
            "write_docs",
            cwd=str(work),
            source="sample",
            worktree=str(worktree),
            operations=[doc_1, _update("doc-2", doc_2_version, set={"name": {"@file": path}})],
            atomic=False,
        )
        for path in paths
    ]
    # 検証
    reasons = [
        "作業場所の外部",
        "作業場所の外部",
        "作業場所の外部",
        "ファイルがありません",
        "通常のファイルではありません",
        "UTF-8",
        "上限",
    ]
    assert [result.is_error for result in results] == [True] * 7
    assert [result.text.startswith("InvalidArgumentError") for result in results] == [True] * 7
    assert ["path: operations[1].set.name" in result.text for result in results] == [True] * 7
    assert [reason in result.text for reason, result in zip(reasons, results, strict=True)] == [
        True
    ] * 7
    assert "3145728" in results[6].text
    assert "3145729" in results[6].text
    assert [OUTSIDE_MARKER in result.text for result in results] == [False] * 7
    assert [OUTSIDE_MARKER in str(result.structured) for result in results] == [False] * 7
    assert _tree(worktree) == before


def test_error_when_text_file_malformed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """ファイルの指定の形式の誤りと、指定できない引数を断る（異常系）。"""
    # 準備
    source, env, work = _workplace_setup(make_source, make_server, tmp_path)
    worktree = add_worktree(source.folder, "x")
    (work / "name.txt").write_text("a", encoding="utf-8")
    version = _version(worktree / "docs" / "doc-1.yaml")
    file: dict[str, object] = {"@file": "name.txt"}
    empty: dict[str, object] = {"@file": ""}
    operations = [
        _update("doc-1", version, set={"name": {**file, "extra": "x"}}),
        _update("doc-1", version, set={"name": empty}),
        _update("doc-1", version, remove_from={"tags": [file]}),
        _update("doc-1", version, text_edits=[{"field": "name", "old": file, "new": "x"}]),
        _update("doc-1", version, text_edits=[{"field": "name", "old": "文書", "new": empty}]),
    ]
    before = _tree(worktree)
    # 実行
    results = [
        env.call(
            "write_docs",
            cwd=str(work),
            source="sample",
            worktree=str(worktree),
            operations=[operation],
        )
        for operation in operations
    ]
    # 検証
    assert [result.is_error for result in results] == [True] * 5
    assert ["InvalidArgumentError" in result.text for result in results] == [
        True,
        True,
        True,
        False,
        False,
    ]
    assert "path: operations[0].set.name" in results[0].text
    assert "path: operations[0].set.name" in results[1].text
    assert "path: operations[0].remove_from.tags[0]" in results[2].text
    assert "text_edits.0.old" in results[3].text
    assert "text_edits.0.new" in results[4].text
    assert _tree(worktree) == before


# `name` を 10 文字までにした、直コミットの配信元の種類 note のスキーマ
SHORT_NAME_SCHEMA = (
    "type: object\n"
    "required: [id, name]\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string, maxLength: 10}\n"
    "  description: {type: string}\n"
)


def test_error_when_text_file_content_invalid(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """ファイルの内容の違反を、同じ内容を文字列で指定した場合と同じエラーにする（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files={
            "notes/n1.yaml": "id: n1\nname: メモ 1\n",
            "schemas/note.schema.yaml": SHORT_NAME_SCHEMA,
        }
    )
    direct.spec.scope_write = [direct.folder, direct.local]
    env = make_server(direct.spec)
    secret = "".join(("gh", "p_", "A1b2C3d4" * 4, "E5f6"))
    texts = {
        "long.txt": "10 文字を超える長い名前",
        "broken.yaml": "id: n1\nname: メモ 1\nsummary: b: c\n",
        "secret.txt": secret,
        "name.txt": "名前",
    }
    for name, text in texts.items():
        (direct.local / name).write_text(text, encoding="utf-8")
    version = _version(direct.develop / "notes" / "n1.yaml")
    in_x: dict[str, object] = {"worktree": str(direct.x)}

    def requests(
        value: Callable[[str], object],
    ) -> list[tuple[dict[str, object], dict[str, object]]]:
        """違反ごとの操作と追加の引数を、ファイルの名前から作る値で組み立てる。"""
        return [
            (_update("n1", version, set={"name": value("long.txt")}), in_x),
            (
                {
                    "op": "replace",
                    "id": "n1",
                    "expected_version": version,
                    "content": value("broken.yaml"),
                },
                in_x,
            ),
            (
                _update("n1", version, set={"description": value("secret.txt")}),
                {"commit": NOTE_COMMIT},
            ),
            (_update("n1", "0000000", set={"name": value("name.txt")}), in_x),
        ]

    def send(value: Callable[[str], object]) -> list[ToolResult]:
        """違反ごとの要求を 1 件ずつ送信する。"""
        return [
            env.call(
                "write_docs",
                cwd=str(direct.local),
                source="sample",
                operations=[operation],
                **extra,
            )
            for operation, extra in requests(value)
        ]

    before = (_git_state(direct, run_git), _tree(direct.x))
    # 実行
    by_file = send(lambda name: {"@file": name})
    by_text = send(lambda name: texts[name])
    # 検証
    assert [result.is_error for result in by_file] == [True] * 4
    assert [result.text.split(":")[0] for result in by_file] == [
        "ValidationFailedError",
        "ValidationFailedError",
        "ValidationFailedError",
        "VersionMismatchError",
    ]
    assert [result.text for result in by_file] == [result.text for result in by_text]
    assert "秘密の値（github-token）を含む" in by_file[2].text
    assert secret not in by_file[2].text
    assert secret not in str(by_file[2].structured)
    assert (_git_state(direct, run_git), _tree(direct.x)) == before
