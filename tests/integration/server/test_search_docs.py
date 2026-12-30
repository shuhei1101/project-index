import hashlib
import itertools
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.shared.narrowing import as_yaml_list, as_yaml_object
from tests.conftest import contents, dig, objects, strings
from tests.integration.server.conftest import (
    JSON_COLUMNS,
    PARSE_STORE,
    SAMPLE_SCHEMA,
    DirectCommitSource,
    SourceSpec,
    json_columns_row,
    json_notes_files,
    loaded_counts,
    loaded_logs,
    lock_parse_store,
    put_git,
    read_parse_store,
    sqlite_files,
    wait_for,
    write_json_notes_db,
    write_notes_db,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.sources.types import DocumentTable
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlObject, YamlValue
    from tests.integration.server.conftest import (
        LoadingServerEnv,
        ServerEnv,
        ServerRun,
        ToolResult,
    )

FILES_SCHEMA = Path(__file__).parents[3] / "templates" / "files.schema.yaml"
BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"
BY_ID = {"field": "id", "op": "eq", "values": ["doc-2", "doc-1"]}
DOC_1 = {"field": "id", "op": "eq", "values": ["doc-1"]}
NOTES_ROWS = (
    "  - id: notes\n"
    "    paths: [notes/**/files.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
SEARCH_WORD = {"field": "body", "op": "contains", "values": ["検索"]}
IN_ARCHIVE = {"field": "@path", "op": "glob", "values": ["notes/archive/**"]}
OUTSIDE_LINE = "作業範囲の外（参考）"
OUTSIDE_LOG = "作業範囲の外を読んだ"
OUTSIDE_HINT = "outside_scope: true"
OBJECT_TAGS_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [rules/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    '    metadata: {tags: "tags[].name", main_tags: "tags[main].name"}\n'
)
OBJECT_TAGS_SCHEMA = (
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
TAG_MCP = {"field": "tags", "op": "eq", "values": ["mcp"]}
# 配列の中のオブジェクトのキー（`uses[].id`）を持つ種類の配信元
USES_CONFIG = (
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: templates\n"
    "    paths: [templates/*.yaml]\n"
    "    schema: schemas/template.schema.yaml\n"
)
USES_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  uses:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
    "      properties:\n"
    "        id: {type: string}\n"
)
USES_FILES = {
    "project-index.yaml": USES_CONFIG,
    "schemas/template.schema.yaml": USES_SCHEMA,
    "templates/t1.yaml": "id: t1\nname: 素材 1\nuses:\n  - {id: compare}\n  - {id: list}\n",
    "templates/t2.yaml": "id: t2\nname: 素材 2\nuses:\n  - {id: compare-x}\n",
}
# allOf・anyOf・oneOf と、自分自身を指す `$ref`（`$defs.node`）で項目を定義した種類の配信元
COMPOSITION_SCHEMA = (
    "type: object\n"
    "allOf:\n"
    "  - properties:\n"
    "      top: {type: string}\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "  a:\n"
    "    allOf:\n"
    "      - type: object\n"
    "        properties:\n"
    "          x: {type: string}\n"
    "  b:\n"
    "    anyOf:\n"
    "      - type: object\n"
    "        properties:\n"
    "          y: {type: string}\n"
    "      - type: 'null'\n"
    "  c:\n"
    "    oneOf:\n"
    "      - type: object\n"
    "        properties:\n"
    "          z: {type: string}\n"
    "      - type: string\n"
    "  tree: {$ref: '#/$defs/node'}\n"
    "$defs:\n"
    "  node:\n"
    "    type: object\n"
    "    properties:\n"
    "      name: {type: string}\n"
    "      children:\n"
    "        type: array\n"
    "        items: {$ref: '#/$defs/node'}\n"
)
COMPOSITION_FILES = {
    "project-index.yaml": USES_CONFIG,
    "schemas/template.schema.yaml": COMPOSITION_SCHEMA,
    "templates/t1.yaml": (
        "id: t1\nname: 素材 1\ntop: t1\na: {x: x1}\nb: {y: y1}\nc: {z: z1}\n"
        "tree: {name: root, children: [{name: leaf}]}\n"
    ),
    "templates/t2.yaml": "id: t2\nname: 素材 2\ntop: t2\nb: null\nc: s\n",
}
MAIN_TAG_MCP = {"field": "main_tags", "op": "eq", "values": ["mcp"]}
NOTES_A = {"field": "id", "op": "eq", "values": ["notes/a.md"]}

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
COMMON_SCHEMA = "$defs:\n  summary:\n    type: string\n"
MISSING_REF = "missing.schema.yaml#/$defs/summary"
ENTRIES = [{"summary": "a", "children": [{"summary": "b"}]}]
# 最上位の `$ref` と同じ階層に `properties` を持ち、参照先が知らないキーを断るスキーマ
SIBLING_REF_SCHEMA = (
    "$ref: 'common.schema.yaml#/$defs/note'\n"
    "properties:\n"
    "  type: {const: effect}\n"
    "  extra: {type: string}\n"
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
)
# `name` が別のファイルの定義を指すスキーマ
NAME_REF_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {$ref: 'common.schema.yaml#/$defs/name'}\n"
)
NAME_COMMON_SCHEMA = "$defs:\n  name:\n    type: string\n"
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


def _notes_files(
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    notes: dict[str, str],
    tagged: tuple[str, ...] = (),
) -> dict[str, str]:
    """sample の文書 2 件を除き、管理用の YAML で Markdown を配信する行 `notes` と notes の文書を持つファイル一式を作る。

    管理用の YAML はフォルダごとに `files.yaml` を置き、`tagged` に挙げたファイルにはタグ `x` を付ける。
    """
    indexes: dict[str, list[str]] = {}
    for name in notes:
        folder, _, base = name.rpartition("/")
        tags = "    tags: [x]\n" if name in tagged else ""
        indexes.setdefault(folder, []).append(f"  - path: {base}\n{tags}")
    index_files = {
        f"{folder}/files.yaml": "files:\n" + "".join(rows) for folder, rows in indexes.items()
    }
    files = sample_file_set(
        **{"project-index.yaml": sample_config_text(NOTES_ROWS), **index_files, **notes}
    )
    return {name: text for name, text in files.items() if not name.startswith("docs/")}


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """source を省いて作業中の配信元の一覧を返す（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    # 実行
    result = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["sample"]},
        view="summary",
    )
    # 検証
    rows = [line for line in result.text.splitlines() if line.startswith("| doc-")]
    assert not result.is_error
    assert result.text.startswith("sample: 該当 2 件・返却した 2 件")
    assert [row.split("|")[1].strip() for row in rows] == ["doc-1", "doc-2"]
    assert all(re.search(r"\| [0-9a-f]{6} \|$", row) for row in rows)
    assert result.structured is None


def test_normal_when_full(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """ID で絞って view: full で本文を返す（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    head = run_git(source.folder, "rev-parse", "HEAD").strip()
    folder = source.folder
    arguments = {"cwd": str(folder), "filter": BY_ID, "view": "full"}
    # 実行
    markdown = env.call("search_docs", **arguments)
    as_json = env.call("search_docs", format="json", **arguments)
    cut = env.call("search_docs", format="json", max_chars_per_field=10, **arguments)
    snippets = env.call(
        "search_docs",
        cwd=str(folder),
        filter={"field": "body", "op": "contains", "values": ["文書 1"]},
        view="full",
        snippets={"context_lines": 1, "max_per_doc": 3},
        format="json",
    )
    summary = env.call("search_docs", cwd=str(folder), view="summary", format="json")
    revision = env.call("search_docs", ref=head, **arguments)
    revision_json = env.call("search_docs", ref=head, format="json", **arguments)
    # 検証
    documents = re.findall(r"<document[^>]*>(.*?)</document>", markdown.text, flags=re.S)
    assert len(documents) == 2
    assert "id: doc-2" in documents[0]
    assert "id: doc-1" in documents[1]
    assert f'<document path="{folder}/docs/doc-2.yaml" scope="full">' in markdown.text
    assert f'<document path="{folder}/docs/doc-1.yaml" scope="full">' in markdown.text
    assert as_json.structured is not None
    assert as_json.structured == as_json.data
    assert [dig(item, "id") for item in as_yaml_list(dig(as_json.data, "items"))] == [
        "doc-2",
        "doc-1",
    ]
    assert "id: doc-2" in contents(dig(as_json.data, "items", 0, "values", "body"))
    assert [
        (dig(item, "path"), dig(item, "scope")) for item in as_yaml_list(dig(as_json.data, "items"))
    ] == [
        (f"{folder}/docs/doc-2.yaml", "full"),
        (f"{folder}/docs/doc-1.yaml", "full"),
    ]
    assert [dig(item, "scope") for item in as_yaml_list(dig(cut.data, "items"))] == [
        "section",
        "section",
    ]
    assert [dig(item, "scope") for item in as_yaml_list(dig(snippets.data, "items"))] == ["section"]
    assert [dig(item, "scope") for item in as_yaml_list(dig(summary.data, "items"))] == [
        "summary",
        "summary",
    ]
    assert "<document>" in revision.text
    assert "path=" not in revision.text
    assert all(
        "path" not in item and "scope" not in item
        for item in objects(dig(revision_json.data, "items"))
    )


def test_normal_when_snippets(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """regex を行単位で当て、当たった行を行番号つきの抜粋で返す（正常系）。"""
    # 準備
    doc_1 = "\n".join(
        [
            "id: doc-1",
            "name: 文書 1",
            "## 手順",
            "description: 1 件目",
            "tags: [a]",
            "# 補足",
            "# 補足 2",
            "# 本文の途中の ## は当たらない",
        ]
    )
    source = make_source("sample", sample_file_set(**{"docs/doc-1.yaml": doc_1 + "\n"}))
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "filter": {"field": "body", "op": "regex", "values": ["^## "]},
        "view": "full",
        "snippets": {"before": 0, "after": 1},
    }
    # 実行
    markdown = env.call("search_docs", **arguments)
    as_json = env.call("search_docs", format="json", **arguments)
    contains = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "body", "op": "contains", "values": ["手順"]},
        view="full",
        snippets={"context_lines": 1},
    )
    anchor = env.call(
        "search_docs",
        **{**arguments, "filter": {"field": "body", "op": "regex", "values": ["\\A\\S"]}},
    )
    # 検証
    lines = markdown.text.splitlines()
    item = dig(as_json.data, "items", 0)
    assert markdown.text.startswith("sample: 該当 1 件・返却した 1 件")
    assert "3:## 手順" in lines
    assert "4-description: 1 件目" in lines
    assert not any(line.startswith(("2-", "2:", "8-", "8:")) for line in lines)
    assert [dig(entry, "id") for entry in as_yaml_list(dig(as_json.data, "items"))] == ["doc-1"]
    assert len(as_yaml_list(dig(item, "snippets"))) == 1
    assert dig(item, "snippets", 0, "lines") == [
        {"line": 3, "text": "## 手順", "hit": True},
        {"line": 4, "text": "description: 1 件目", "hit": False},
    ]
    assert dig(item, "scope") == "section"
    context_lines = contains.text.splitlines()
    assert context_lines.count("2-name: 文書 1") == 1
    assert context_lines.count("3:## 手順") == 1
    assert context_lines.count("4-description: 1 件目") == 1
    assert "<document" in anchor.text
    assert "1:id: doc-1" in anchor.text.splitlines()


def test_normal_when_count_grouped(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """view: count と group_by で件数と正規化した値ごとの件数だけを返す（正常系）。"""
    # 準備
    doc_2 = sample_doc_text("doc-2", "文書 2", description="2 件目", tags=["a", "Ａ", "b"])
    source = make_source("sample", sample_file_set(**{"docs/doc-2.yaml": doc_2}))
    env = make_server(source)
    # 実行
    result = env.call(
        "search_docs", cwd=str(source.folder), view="count", group_by="tags", format="json"
    )
    # 検証
    assert result.data["total_count"] == 2
    assert result.data["groups"] == [{"value": "a", "count": 2}, {"value": "b", "count": 1}]
    assert not result.data.get("items")


def test_normal_when_ordered_and_limited(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
    commit_all: Callable[..., str],
) -> None:
    """order_by の複数キーで並べ、limit を丸め、max_chars で打ち切る（正常系）。"""
    # 準備
    older = {
        f"docs/a-{n:03d}.yaml": sample_doc_text(f"a-{n:03d}", "旧", description="x" * (100 + n))
        for n in range(1, 61)
    }
    newer = {
        f"docs/b-{n:03d}.yaml": sample_doc_text(f"b-{n:03d}", "新", description="x" * (100 + n))
        for n in range(1, 61)
    }
    files = sample_file_set(**older)
    del files["docs/doc-1.yaml"], files["docs/doc-2.yaml"]
    source = make_source("sample", files, date="2026-01-01T00:00:00+09:00")
    commit_all(source.folder, newer, "docs: 新しい文書", date="2026-02-01T00:00:00+09:00")
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "order_by": [
            {"field": "updated", "direction": "desc"},
            {"field": "@chars", "direction": "asc"},
        ],
        "format": "json",
    }
    # 実行
    first = env.call("search_docs", limit=150, **arguments)
    second = env.call("search_docs", limit=150, max_chars=500, **arguments)
    third = env.call(
        "search_docs",
        limit=150,
        max_chars=500,
        cursor=second.data["next_cursor"],
        **arguments,
    )
    # 検証
    ids = [dig(item, "id") for item in as_yaml_list(dig(first.data, "items"))]
    assert len(ids) == 100
    assert (ids[0], ids[59], ids[60], ids[99]) == ("b-001", "b-060", "a-001", "a-040")
    assert any("100" in note for note in strings(dig(first.data, "notes")))
    assert first.data["next_cursor"]
    assert second.data["truncated"] is True
    assert second.data["next_cursor"]
    assert any("view: ids" in note for note in strings(dig(second.data, "notes")))
    second_ids = [dig(item, "id") for item in as_yaml_list(dig(second.data, "items"))]
    third_ids = [dig(item, "id") for item in as_yaml_list(dig(third.data, "items"))]
    assert third_ids
    assert set(second_ids).isdisjoint(third_ids)


def test_normal_when_source_all(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """source: * で参照できる全配信元を横断する（正常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    other = make_source("other", scope_read=[Path("/nonexistent-other")])
    env = make_server(sample, notes, other)
    # 実行
    result = env.call("search_docs", cwd=str(sample.folder), source="*", format="json")
    # 検証
    sources = {str(dig(item, "source")) for item in as_yaml_list(dig(result.data, "items"))}
    assert not result.is_error
    assert sources == {"sample", "notes"}
    assert result.data["per_source"] == {"sample": 2, "notes": 2}


def test_normal_when_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_doc_text: Callable[..., str],
) -> None:
    """worktree か cwd で指したワークツリーの文書を返す（正常系）。"""
    # 準備
    source = make_source("sample")
    worktree = add_worktree(source.folder, "x")
    (worktree / "docs" / "doc-1.yaml").write_text(
        sample_doc_text("doc-1", "ワークツリーの名前"), encoding="utf-8"
    )
    env = make_server(source)
    arguments = {"filter": DOC_1, "view": "full"}
    # 実行
    by_worktree = env.call(
        "search_docs", cwd=str(source.folder), worktree=str(worktree), **arguments
    )
    by_cwd = env.call("search_docs", cwd=str(worktree), **arguments)
    by_clone = env.call("search_docs", cwd=str(source.folder), **arguments)
    # 検証
    assert "name: ワークツリーの名前" in by_worktree.text
    assert "name: ワークツリーの名前" in by_cwd.text
    assert "name: 文書 1" in by_clone.text
    assert "ワークツリーの名前" not in by_clone.text
    assert f'<document path="{worktree}/docs/doc-1.yaml" scope="full">' in by_worktree.text
    assert f'<document path="{worktree}/docs/doc-1.yaml" scope="full">' in by_cwd.text
    assert f'<document path="{source.folder}/docs/doc-1.yaml" scope="full">' in by_clone.text


def test_normal_when_worktree_adds_row(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
    sample_doc_text: Callable[..., str],
) -> None:
    """ワークツリーの配信元の設定にだけある documents の行の文書を返す（正常系）。"""
    # 準備
    source = make_source("sample")
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    notes_row = "  - id: notes\n    paths: [notes/*.yaml]\n    schema: schemas/sample.schema.yaml\n"
    (worktree / "project-index.yaml").write_text(sample_config_text(notes_row), encoding="utf-8")
    (worktree / "notes").mkdir()
    (worktree / "notes" / "N-1.yaml").write_text(
        sample_doc_text("N-1", "ノート 1"), encoding="utf-8"
    )
    notes = {"field": "kind", "op": "eq", "values": ["notes"]}
    # 実行
    by_worktree = env.call(
        "search_docs", cwd=str(source.folder), worktree=str(worktree), filter=notes, format="json"
    )
    by_cwd = env.call("search_docs", cwd=str(worktree), filter=notes, format="json")
    grouped = env.call(
        "search_docs",
        cwd=str(source.folder),
        worktree=str(worktree),
        view="count",
        group_by="kind",
        format="json",
    )
    by_clone = env.call("search_docs", cwd=str(source.folder), filter=notes, format="json")
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(by_worktree.data, "items"))] == ["N-1"]
    assert [dig(item, "id") for item in as_yaml_list(dig(by_cwd.data, "items"))] == ["N-1"]
    assert {"value": "notes", "count": 1} in as_yaml_list(dig(grouped.data, "groups"))
    assert not by_clone.data.get("items")


def test_normal_when_worktree_metadata_changed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """ワークツリーの設定でメタデータの対応を変えると、次の呼び出しから変えた後の対応で返す（正常系）。"""
    # 準備
    refs = [{"to": "doc-2", "type": "references"}]
    files = sample_file_set(**{"docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", refs=refs)})
    source = make_source("sample", files)
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "filter": {"field": "id", "op": "eq", "values": ["doc-1"]},
        "fields": ["related"],
        "format": "json",
    }
    before = env.call("search_docs", worktree=str(worktree), **arguments)
    # ワークツリーの設定だけ、行の metadata に related: refs を追加し、commit しない
    (worktree / "project-index.yaml").write_text(
        sample_config_text().replace(
            "    schema: schemas/sample.schema.yaml\n",
            "    schema: schemas/sample.schema.yaml\n    metadata:\n      related: refs\n",
        ),
        encoding="utf-8",
    )
    # 実行
    after = env.call("search_docs", worktree=str(worktree), **arguments)
    by_clone = env.call("search_docs", **arguments)
    # 検証
    assert not as_yaml_object(dig(before.data, "items", 0, "values")).get("related")
    assert dig(after.data, "items", 0, "values", "related") == [
        {"to": "doc-2", "type": "references"}
    ]
    assert not as_yaml_object(dig(by_clone.data, "items", 0, "values")).get("related")


# `on: [read]` の検査 `check` を行 `sample` に持たせる設定の追記
READ_VALIDATOR = (
    "    validators: [check]\n"
    "validators:\n"
    "  - id: check\n"
    "    run: [python3, scripts/{script}]\n"
    "    on: [read]\n"
)


def _violations_script(rule: str | None) -> str:
    """標準入力を読み、`rule` があればその違反を 1 件出す検査のスクリプトを返す。"""
    found = f'[{{"rule": "{rule}"}}]' if rule else "[]"
    return f"import sys\nsys.stdin.read()\nprint('{found}')\n"


def test_normal_when_worktree_validator_changed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """ワークツリーで読み取りの検査のスクリプトや行を変えると、次の呼び出しから変えた後の違反を返す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(READ_VALIDATOR.format(script="check.py")),
            "scripts/check.py": _violations_script(None),
            "scripts/check_b.py": _violations_script("rule-b"),
        }
    )
    source = make_source("sample", files)
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "filter": {"field": "id", "op": "eq", "values": ["doc-1"]},
        "format": "json",
    }
    # 実行
    first = env.call("search_docs", worktree=str(worktree), **arguments)
    # ワークツリーのスクリプトだけを書き換え、commit しない
    (worktree / "scripts" / "check.py").write_text(_violations_script("rule-a"), encoding="utf-8")
    second = env.call("search_docs", worktree=str(worktree), **arguments)
    # ワークツリーの設定の行の run だけを変え、commit しない
    (worktree / "project-index.yaml").write_text(
        sample_config_text(READ_VALIDATOR.format(script="check_b.py")), encoding="utf-8"
    )
    third = env.call("search_docs", worktree=str(worktree), **arguments)
    by_clone = env.call("search_docs", **arguments)
    # 検証
    assert not [note for note in strings(first.data.get("notes", [])) if note.startswith("doc-1:")]
    assert "doc-1: check: rule-a（$）" in strings(second.data.get("notes", []))
    assert "doc-1: check: rule-b（$）" in strings(third.data.get("notes", []))
    assert not [note for note in strings(third.data.get("notes", [])) if "rule-a" in note]
    assert not [
        note for note in strings(by_clone.data.get("notes", [])) if note.startswith("doc-1:")
    ]


def test_error_when_worktree_config_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
) -> None:
    """ワークツリーの配信元の設定が検証に通らなければ、違反を添えて断る（異常系）。"""
    # 準備
    source = make_source("sample")
    worktree = add_worktree(source.folder, "x")
    env = make_server(source)
    (worktree / "project-index.yaml").write_text(
        sample_config_text().replace(
            "    paths: [docs/*.yaml]\n", "    paths: [docs/*.yaml]\n    typo: x\n"
        ),
        encoding="utf-8",
    )
    # 実行
    by_worktree = env.call("search_docs", cwd=str(source.folder), worktree=str(worktree))
    by_clone = env.call("search_docs", cwd=str(source.folder), filter=DOC_1)
    # 検証
    assert by_worktree.is_error
    assert "ValidationFailedError" in by_worktree.text
    assert "documents[0].typo" in by_worktree.text
    assert not by_clone.is_error
    assert "doc-1" in by_clone.text


def test_normal_when_seen(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_doc_text: Callable[..., str],
) -> None:
    """同じ会話で同じバージョンの本文を 2 回目は省く（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    arguments = {"cwd": str(source.folder), "filter": DOC_1, "view": "full"}
    body = "id: doc-1\nname: 文書 1"
    # 実行
    first = env.call("search_docs", session_id="s1", **arguments)
    second = env.call("search_docs", session_id="s1", **arguments)
    second_json = env.call("search_docs", session_id="s1", format="json", **arguments)
    repeated = env.call("search_docs", session_id="s1", repeat_seen=True, **arguments)
    other_session = env.call("search_docs", session_id="s2", **arguments)
    summary = env.call(
        "search_docs", cwd=str(source.folder), session_id="s1", filter=DOC_1, view="summary"
    )
    (source.folder / "docs" / "doc-1.yaml").write_text(
        sample_doc_text("doc-1", "変更後の名前"), encoding="utf-8"
    )
    changed = env.call("search_docs", session_id="s1", **arguments)
    # 検証
    assert body in first.text
    assert "（この会話で返却済み）" in second.text
    assert body not in second.text
    assert "<document>" in second.text
    assert "path=" not in second.text
    assert "path" not in contents(dig(second_json.data, "items", 0))
    assert "scope" not in contents(dig(second_json.data, "items", 0))
    assert body in repeated.text
    assert body in other_session.text
    assert "1 件目" in summary.text
    assert "id: doc-1\nname: 変更後の名前" in changed.text


def test_normal_when_files_index(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """管理用の YAML の各行を文書にし、名前の既定と本文のファイルの場所を返す（正常系）。"""
    # 準備
    src_row = (
        "  - id: src\n"
        "    paths: [src/files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
    )
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(src_row),
            "schemas/files.schema.yaml": FILES_SCHEMA.read_text(encoding="utf-8"),
            "docs/doc-2.yaml": "id: doc-2\n",
            "src/files.yaml": (
                "files:\n  - path: a.py\n    tags: [auth, code]\n  - path: b.py\n    name: 部品 B\n"
            ),
            "src/a.py": "a = 1\n",
            "src/b.py": "b = 2\n",
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    one = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "id", "op": "eq", "values": ["src/a.py"]},
        view="full",
        format="json",
    )
    markdown = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "id", "op": "eq", "values": ["src/a.py"]},
        view="full",
    )
    everything = env.call("search_docs", cwd=str(source.folder), view="summary", format="json")
    # 検証
    item = dig(one.data, "items", 0)
    names = {
        dig(row, "id"): dig(row, "values", "name")
        for row in as_yaml_list(dig(everything.data, "items"))
    }
    assert dig(item, "id") == "src/a.py"
    assert dig(item, "values", "name") == "a"
    assert dig(item, "values", "tags") == ["auth", "code"]
    assert dig(item, "values", "path") == "a.py"
    assert dig(item, "path") == f"{source.folder}/src/a.py"
    assert dig(item, "scope") == "full"
    assert dig(item, "values", "body") == "a = 1\n"
    assert f'<document path="{source.folder}/src/a.py" scope="full">' in markdown.text
    assert names["src/b.py"] == "部品 B"
    assert names["doc-2"] == "doc-2"
    assert "'files' is a required property" not in one.text
    assert "'files' is a required property" not in everything.text


ABSENT_ROW = (
    "  - id: notes\n"
    "    paths: [notes/index.yaml]\n"
    "    schema: schemas/notes.schema.yaml\n"
    "    records: items\n"
    "    body_file: path\n"
)
ABSENT_SCHEMA = (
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
ABSENT_INDEX = (
    "items:\n"
    "  - id: n1\n    path: n1.md\n"
    "  - title: 本文なし\n"
    "  - id: n3\n    path: ''\n"
    "  - id: n4\n    path: n4.md\n"
    "  - id: n5\n    path: n5.md\n"
)


def test_normal_when_body_file_absent(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """`body_file` の列が無い・空の要素を要素を本文にした文書として返し、無いファイルの知らせを 1 行にまとめる（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(ABSENT_ROW),
            "schemas/notes.schema.yaml": ABSENT_SCHEMA,
            "notes/index.yaml": ABSENT_INDEX,
            "notes/n1.md": "# n1\n",
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    result = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["notes"]},
        view="full",
        format="json",
    )
    # 検証
    items = {
        str(dig(item, "id")): as_yaml_object(item)
        for item in as_yaml_list(dig(result.data, "items"))
    }
    index_path = f"{source.folder}/notes/index.yaml"
    loading = [note for note in strings(dig(result.data, "notes")) if "notes/index.yaml" in note]
    assert not result.is_error
    assert sorted(items) == ["n1", "n3", "notes/index.yaml#1"]
    assert dig(items, "n1", "values", "body") == "# n1\n"
    assert dig(items, "n1", "path") == f"{source.folder}/notes/n1.md"
    assert dig(items, "notes/index.yaml#1", "values", "body") == "title: 本文なし\n"
    assert dig(items, "notes/index.yaml#1", "values", "name") == "notes/index.yaml#1"
    assert dig(items, "n3", "values", "body") == "id: n3\npath: ''\n"
    assert [dig(items, key, "path") for key in ("notes/index.yaml#1", "n3")] == [index_path] * 2
    assert [dig(items, key, "scope") for key in ("notes/index.yaml#1", "n3")] == ["section"] * 2
    assert len(loading) == 1
    assert str(dig(loading, 0)).startswith(
        "notes/index.yaml の 2 件を読み込めないので除きました（先頭: items[3]"
    )


def test_normal_when_file_unreadable(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """YAML として読めないファイルを除いて返し、notes で知らせる（正常系）。"""
    # 準備
    source = make_source("sample")
    (source.folder / "docs" / "doc-1.yaml").write_text("a: [1\n", encoding="utf-8")
    env = make_server(source)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), view="summary", format="json")
    # 検証
    notes = " ".join(strings(dig(result.data, "notes")))
    assert not result.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == ["doc-2"]
    assert "docs/doc-1.yaml" in notes
    assert re.search(r"1.*\d+", notes)


def test_error_when_source_not_readable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """scope.read に当たらない配信元を指すと断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    other_files = sample_file_set(**{"docs/doc-1.yaml": "id: secret-1\nname: 秘密\n"})
    other = make_source("other", other_files)
    env = make_server(sample, other)
    # 実行
    with_cwd = env.call("search_docs", cwd=str(sample.folder), source="other")
    without_cwd = env.call("search_docs", source="other")
    # 検証
    for result in (with_cwd, without_cwd):
        assert result.is_error
        assert "other" in result.text
        assert "SourceNotReadableError" in result.text
        assert "secret-1" not in result.text
    assert "sample" in with_cwd.text


def test_error_when_source_not_served(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """起動時の検証で外した配信元を指すと、外した理由を返す（異常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source(
        "broken", {"project-index.yaml": BROKEN_CONFIG}, scope_read=[sample.folder]
    )
    env = make_server(sample, broken)
    # 実行
    result = env.call("search_docs", cwd=str(sample.folder), source="broken")
    # 検証
    assert result.is_error
    assert "SourceNotServedError" in result.text
    assert "broken" in result.text
    assert "documents[0].paths" in result.text


def test_error_when_worktree_not_matched(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    tmp_path: Path,
) -> None:
    """worktrees に当たらない worktree を断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source()
    folder = direct.spec.folder
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = make_server(direct.spec)
    # 実行
    result = env.call("search_docs", cwd=str(folder), worktree=str(elsewhere))
    from_local = env.call(
        "search_docs", cwd=str(direct.local), source="sample", worktree=str(folder)
    )
    # 検証
    assert result.is_error
    assert "WorktreeNotMatchedError" in result.text
    assert str(elsewhere) in result.text
    assert ".claude/worktrees" in result.text
    assert from_local.is_error
    assert from_local.text.splitlines()[0] == (
        f"WorktreeNotMatchedError: worktree に指定した {folder} は、"
        "sample のワークツリーに該当しません"
    )
    assert ".claude/worktrees" in from_local.text


def test_error_when_invalid_argument(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """スキーマに無い項目や型の合わない値を、直し方を添えて断る（異常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    # 実行
    unknown_field = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "nme", "op": "eq", "values": ["x"]},
    )
    bad_value = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "weight", "op": "gt", "values": ["abc"]},
    )
    both_keys = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"and": [DOC_1], "not": {"field": "tags", "op": "eq", "values": ["x"]}},
    )
    matches_condition = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "@matches", "op": "gt", "values": ["1"]},
    )
    sections_and_lines = env.call(
        "search_docs",
        cwd=str(source.folder),
        view="full",
        sections=["a"],
        lines={"offset": 1},
    )
    sections_in_summary = env.call(
        "search_docs", cwd=str(source.folder), view="summary", sections=["a"]
    )
    uses = make_source("uses", USES_FILES)
    dotted = make_server(uses).call(
        "search_docs",
        cwd=str(uses.folder),
        filter={"field": "uses.id", "op": "eq", "values": ["compare"]},
    )
    # 検証
    assert unknown_field.is_error
    assert "InvalidArgumentError" in unknown_field.text
    assert "filter.field" in unknown_field.text
    assert "nme" in unknown_field.text
    assert "describe" in unknown_field.text
    assert bad_value.is_error
    assert "abc" in bad_value.text
    assert "number" in bad_value.text
    assert both_keys.is_error
    assert "and・or・not のどれか 1 つだけを持ってください" in both_keys.text
    assert matches_condition.is_error
    assert "@matches は条件に使用できません" in matches_condition.text
    assert sections_and_lines.is_error
    assert "sections と lines は同時に指定できません" in sections_and_lines.text
    assert sections_in_summary.is_error
    assert "view: full のときだけ指定できます" in sections_in_summary.text
    # 配列の中のキーを `.` で指すと、近い項目の候補に `uses[].id` を返却する
    assert dotted.is_error
    assert "知らない項目です（uses.id）" in dotted.text
    assert "uses[].id" in dotted.text


def test_error_when_ref_not_found(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """解決できない ref を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    env = make_server(sample, notes)
    # 実行
    no_ref = env.call("search_docs", cwd=str(sample.folder), ref="no-such-branch")
    non_git = env.call("search_docs", cwd=str(sample.folder), source="notes", ref="develop")
    # 検証
    assert no_ref.is_error
    assert "RefNotFoundError" in no_ref.text
    assert "no-such-branch" in no_ref.text
    assert non_git.is_error
    assert "ref" in non_git.text


def test_normal_when_excluded_name(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """行の exclude に当たるファイルをその行の文書にせず、他の行に当たればその行の文書として返す（正常系）。"""
    # 準備
    rows = (
        "  - id: rule\n"
        "    paths: [docs/rule/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    exclude: [index.yaml]\n"
        "  - id: index\n"
        "    paths: [docs/**/index.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
    )
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(rows),
            "docs/rule/a.yaml": "id: a\nname: a\n",
            "docs/rule/Rb.yaml": "id: Rb\nname: Rb\n",
            "docs/rule/index.yaml": "id: rule-index\nname: 目次\n",
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    rule = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["rule"]},
        view="summary",
        format="json",
    )
    index = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter={"field": "kind", "op": "eq", "values": ["index"]},
        view="summary",
        format="json",
    )
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(rule.data, "items"))] == ["a", "Rb"]
    assert [dig(item, "id") for item in as_yaml_list(dig(index.data, "items"))] == ["rule-index"]


def test_normal_when_ordered_by_matches(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """not・glob で絞り、@matches を返してよく当たる順に並べる（正常系）。"""
    # 準備
    notes = {
        "notes/a.md": "検索 1\n検索 2\n検索 3\n他\n",
        "notes/b.md": "検索 1\n他\n",
        "notes/archive/c.md": "検索 1\n検索 2\n他\n",
    }
    files = _notes_files(sample_file_set, sample_config_text, notes, tagged=("notes/a.md",))
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    exclude_archive = {"and": [SEARCH_WORD, {"not": IN_ARCHIVE}]}
    by_matches = {"fields": ["@matches"], "order_by": [{"field": "@matches", "direction": "desc"}]}
    # 実行
    ordered = env.call("search_docs", cwd=cwd, filter=exclude_archive, format="json", **by_matches)
    without_not = env.call("search_docs", cwd=cwd, filter=SEARCH_WORD, format="json", **by_matches)
    direct_only = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "@path", "op": "glob", "values": ["notes/files.yaml#*"]},
        format="json",
    )
    under_not = env.call(
        "search_docs",
        cwd=cwd,
        filter={"not": {"and": [SEARCH_WORD, {"field": "tags", "op": "eq", "values": ["x"]}]}},
        fields=["@matches"],
        format="json",
    )
    without_fields = env.call("search_docs", cwd=cwd, filter=exclude_archive, format="json")
    # 検証
    assert [
        (dig(item, "id"), dig(item, "values", "@matches"))
        for item in as_yaml_list(dig(ordered.data, "items"))
    ] == [
        ("notes/a.md", 3),
        ("notes/b.md", 1),
    ]
    assert [
        (dig(item, "id"), dig(item, "values", "@matches"))
        for item in as_yaml_list(dig(without_not.data, "items"))
    ] == [
        ("notes/a.md", 3),
        ("notes/archive/c.md", 2),
        ("notes/b.md", 1),
    ]
    assert [dig(item, "id") for item in as_yaml_list(dig(direct_only.data, "items"))] == [
        "notes/a.md",
        "notes/b.md",
    ]
    assert [
        (dig(item, "id"), dig(item, "values", "@matches"))
        for item in as_yaml_list(dig(under_not.data, "items"))
    ] == [
        ("notes/archive/c.md", 0),
        ("notes/b.md", 0),
    ]
    assert all(
        "@matches" not in contents(dig(item, "values"))
        for item in as_yaml_list(dig(without_fields.data, "items"))
    )


def test_normal_when_part_of_body(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """sections・lines で本文の一部を返し、返却済みに記録しない（正常系）。"""
    # 準備
    lines = [
        "# a",
        "2 行目 検索",
        "## 経緯",
        "経緯の本文",
        "",
        "## 決まったこと",
        "7 行目 検索",
        "詳細",
        "## 残り",
        "残りの本文",
    ]
    text = "\n".join(lines) + "\n"
    files = _notes_files(sample_file_set, sample_config_text, {"notes/a.md": text})
    source = make_source("sample", files)
    env = make_server(source)
    request = {"cwd": str(source.folder), "filter": NOTES_A, "view": "full", "session_id": "s1"}
    decided = "## 決まったこと\n7 行目 検索\n詳細"
    # 実行
    by_section = env.call("search_docs", format="json", sections=["決まったこと"], **request)
    by_lines = env.call("search_docs", format="json", lines={"offset": 3, "limit": 2}, **request)
    whole = env.call("search_docs", format="json", **request)
    again = env.call("search_docs", format="json", sections=["決まったこと"], **request)
    snippeted = env.call(
        "search_docs",
        cwd=str(source.folder),
        filter=SEARCH_WORD,
        view="full",
        sections=["決まったこと"],
        snippets={"context_lines": 0},
        format="json",
    )
    missing = env.call("search_docs", format="json", sections=["無い見出し"], **request)
    markdown = env.call("search_docs", sections=["決まったこと"], **request)
    # 検証
    first = dig(by_section.data, "items", 0)
    assert dig(first, "values", "body") == decided
    assert dig(first, "scope") == "section"
    assert dig(first, "ranges") == [{"start_line": 6, "end_line": 8}]
    assert dig(first, "total_lines") == 10
    assert dig(by_lines.data, "items", 0, "values", "body") == "## 経緯\n経緯の本文"
    assert dig(by_lines.data, "items", 0, "ranges") == [{"start_line": 3, "end_line": 4}]
    assert dig(whole.data, "items", 0, "values", "body") == text
    assert dig(whole.data, "items", 0, "scope") == "full"
    assert "ranges" not in contents(dig(whole.data, "items", 0))
    assert "total_lines" not in contents(dig(whole.data, "items", 0))
    assert dig(again.data, "items", 0, "values", "body") == decided
    assert dig(snippeted.data, "items", 0, "snippets", 0, "lines") == [
        {"line": 7, "text": "7 行目 検索", "hit": True}
    ]
    assert as_yaml_object(dig(missing.data, "items", 0, "values")).get("body", "") == ""
    assert dig(missing.data, "items", 0, "ranges") == []
    assert any("無い見出し" in note for note in strings(dig(missing.data, "notes")))
    assert "notes/a.md: 6-8 行目 / 全 10 行" in markdown.text


def test_normal_when_metadata_mapped(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """列名の違う種類を共通のキーで引く（正常系）。"""
    # 準備
    row = (
        "  - id: decisions\n"
        "    paths: [decisions/*.yaml]\n"
        "    schema: schemas/decision.schema.yaml\n"
        "    metadata: {name: title, description: meta.summary}\n"
    )
    schema = (
        "type: object\n"
        "properties:\n"
        "  id: {type: string}\n"
        "  title: {type: string}\n"
        "  meta:\n"
        "    type: object\n"
        "    properties:\n"
        "      summary: {type: string}\n"
    )
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(row),
            "schemas/decision.schema.yaml": schema,
            "decisions/d1.yaml": "id: d1\ntitle: 決定 1\nmeta:\n  summary: 要約 1\n",
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    by_name = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "name", "op": "eq", "values": ["決定 1"]},
        view="summary",
        format="json",
    )
    by_column = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "title", "op": "eq", "values": ["決定 1"]},
        view="summary",
        format="json",
    )
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(by_name.data, "items"))] == ["d1"]
    assert dig(by_name.data, "items", 0, "values", "name") == "決定 1"
    assert dig(by_name.data, "items", 0, "values", "description") == "要約 1"
    assert [dig(item, "id") for item in as_yaml_list(dig(by_column.data, "items"))] == ["d1"]


def _outside_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """要求のログのうち作業範囲の外を読んだ記録を返す。"""
    return [record.getMessage() for record in caplog.records if OUTSIDE_LOG in record.getMessage()]


def _other_files(
    sample_file_set: Callable[..., dict[str, str]], sample_doc_text: Callable[..., str]
) -> dict[str, str]:
    """文書 o-1・o-2 を持つ配信元 other のファイル一式を返す。"""
    return sample_file_set(
        **{
            "docs/doc-1.yaml": sample_doc_text("o-1", "other 1"),
            "docs/doc-2.yaml": sample_doc_text("o-2", "other 2"),
        }
    )


def test_normal_when_outside_scope(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """outside_scope: true で、scope に当たらない配信元の文書を作業範囲の外として返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    other = make_source("other", _other_files(sample_file_set, sample_doc_text))
    env = make_server(sample, other)
    cwd = str(sample.folder)
    caplog.set_level(logging.INFO)
    # 実行
    full = env.call("search_docs", cwd=cwd, source="other", outside_scope=True, view="full")
    as_json = env.call("search_docs", cwd=cwd, source="other", outside_scope=True, format="json")
    everything = env.call(
        "search_docs", cwd=cwd, source="*", outside_scope=True, view="ids", format="json"
    )
    # 検証
    assert not full.is_error
    assert full.text.splitlines()[0] == OUTSIDE_LINE
    assert full.text.count('outside_scope="true"') == 2
    assert as_json.data["outside_scope"] is True
    assert {str(dig(item, "id")) for item in as_yaml_list(dig(as_json.data, "items"))} == {
        "o-1",
        "o-2",
    }
    assert any(cwd in message and "other" in message for message in _outside_logs(caplog))
    assert {str(dig(item, "id")) for item in as_yaml_list(dig(everything.data, "items"))} == {
        "doc-1",
        "doc-2",
    }


def test_error_when_outside_read_disabled(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """outside_read: false の配信元は outside_scope: true でも断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    closed = make_source("other", outside_read=False)
    opened = make_source("open")
    env = make_server(sample, closed, opened)
    cwd = str(sample.folder)
    caplog.set_level(logging.INFO)
    # 実行
    refused = env.call("search_docs", cwd=cwd, source="other", outside_scope=True)
    guided = env.call("search_docs", cwd=cwd, source="open")
    # 検証
    assert refused.is_error
    assert "SourceNotReadableError" in refused.text
    assert "other" in refused.text
    assert OUTSIDE_HINT not in refused.text
    assert _outside_logs(caplog) == []
    assert guided.is_error
    assert OUTSIDE_HINT in guided.text


def _term_ids(env: ServerEnv, cwd: str, term: str) -> list[str]:
    """term で引いた文書の ID を並べる。"""
    result = env.call("search_docs", cwd=cwd, term=term, view="ids", format="json")
    return [str(dig(item, "id")) for item in as_yaml_list(result.data.get("items", []))]


def test_normal_when_term(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    alias_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """term で alias_type を持つ行の文書を name・aliases の語で引く（正常系）。"""
    # 準備
    doc_1 = sample_doc_text("doc-1", "担当範囲の文書", description="担当範囲の説明")
    sample = make_source("sample", alias_file_set(**{"docs/doc-1.yaml": doc_1}))
    plain = make_source("plain")
    env = make_server(sample, plain)
    cwd = str(sample.folder)
    # 実行
    by_alias = _term_ids(env, cwd, "担当範囲")
    by_name = _term_ids(env, cwd, "作業範囲")
    by_upper = _term_ids(env, cwd, "SCOPE")
    by_part = _term_ids(env, cwd, "担当")
    no_rows = env.call(
        "search_docs", cwd=str(plain.folder), term="担当範囲", view="ids", format="json"
    )
    # 検証
    assert by_alias == ["scope"]
    assert by_name == ["scope"]
    assert by_upper == ["scope"]
    assert by_part == []
    assert not no_rows.data.get("items")
    assert any("alias_type" in note for note in strings(dig(no_rows.data, "notes")))


def test_normal_when_tags_are_objects(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """tags[].name で取り出したタグと main_tags で絞り、数える（正常系）。"""
    # 準備
    files = {
        "project-index.yaml": OBJECT_TAGS_CONFIG,
        "schemas/rule.schema.yaml": OBJECT_TAGS_SCHEMA,
        "rules/r1.yaml": (
            "id: r1\nname: 規約 1\ntags:\n  - {name: mcp, main: true}\n  - {name: 設計}\n"
        ),
        "rules/r2.yaml": (
            "id: r2\nname: 規約 2\ntags:\n  - {name: MCP}\n  - {name: 設計, main: true}\n"
        ),
    }
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    by_tags = env.call("search_docs", cwd=cwd, filter=TAG_MCP, view="ids", format="json")
    by_main = env.call("search_docs", cwd=cwd, filter=MAIN_TAG_MCP, view="ids", format="json")
    counted = env.call("search_docs", cwd=cwd, view="count", group_by="tags", format="json")
    picked = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "id", "op": "eq", "values": ["r1"]},
        fields=["tags", "main_tags"],
        format="json",
    )
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(by_tags.data, "items"))] == ["r1", "r2"]
    assert [dig(item, "id") for item in as_yaml_list(dig(by_main.data, "items"))] == ["r1"]
    # 表記違いの mcp・MCP は 1 つにまとめる（表記は同数なら値の昇順で先のもの）
    assert counted.data["groups"] == [{"value": "MCP", "count": 2}, {"value": "設計", "count": 2}]
    values = dig(picked.data, "items", 0, "values")
    assert dig(values, "tags") == ["mcp", "設計"]
    assert dig(values, "main_tags") == ["mcp"]


def test_normal_when_array_item_keys(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """配列の中のオブジェクトのキーを uses[].id で指し、要素ごとの値で完全一致で絞り、数える（正常系）。"""
    # 準備
    source = make_source("sample", USES_FILES)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    compare = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "uses[].id", "op": "eq", "values": ["compare"]},
        view="ids",
        format="json",
    )
    both = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "uses[].id", "op": "eq", "values": ["compare", "list"], "match": "all"},
        view="ids",
        format="json",
    )
    counted = env.call("search_docs", cwd=cwd, view="count", group_by="uses[].id", format="json")
    picked = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "id", "op": "eq", "values": ["t1"]},
        order_by=[{"field": "uses[].id"}],
        fields=["uses[].id"],
        format="json",
    )
    # 検証
    # compare は compare-x に部分一致しない
    assert [dig(item, "id") for item in as_yaml_list(dig(compare.data, "items"))] == ["t1"]
    assert [dig(item, "id") for item in as_yaml_list(dig(both.data, "items"))] == ["t1"]
    assert counted.data["groups"] == [
        {"value": "compare", "count": 1},
        {"value": "compare-x", "count": 1},
        {"value": "list", "count": 1},
    ]
    assert not picked.is_error
    assert dig(picked.data, "items", 0, "values", "uses[].id") == ["compare", "list"]


def test_normal_when_relative_ref_in_defs(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """$defs の中の相対パスの参照を解決して検査し、文書を返す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": DEFS_REF_SCHEMA,
            "schemas/common.schema.yaml": COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", entries=ENTRIES),
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), filter=DOC_1, format="json")
    # 検証
    assert not result.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == ["doc-1"]
    assert [
        note for note in strings(result.data.get("notes", [])) if note.startswith("doc-1:")
    ] == []


def test_normal_when_cyclic_ref_in_other_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """別のファイルの中で循環する参照をそのファイルの定義を指したまま検査し、文書を返す（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": TREE_REF_SCHEMA,
            "schemas/common.schema.yaml": TREE_COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", tree=TREE),
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), filter=DOC_1, format="json")
    # 検証
    assert not result.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == ["doc-1"]
    assert [
        note for note in strings(result.data.get("notes", [])) if note.startswith("doc-1:")
    ] == []


def test_normal_when_ref_has_sibling_keywords(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """種類のスキーマの `$ref` の参照先と、`$ref` と同じ階層のキーの両方を満たすかで検査し、文書を返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": SIBLING_REF_SCHEMA,
            "schemas/common.schema.yaml": SIBLING_COMMON_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", type="effect"),
            "docs/doc-2.yaml": sample_doc_text("doc-2", "文書 2", type="other"),
            "docs/doc-3.yaml": sample_doc_text("doc-3", "文書 3", type="effect", extra="x"),
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    checked = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "id", "op": "eq", "values": ["doc-1", "doc-2", "doc-3"]},
        format="json",
    )
    filtered = env.call(
        "search_docs",
        cwd=cwd,
        filter={
            "and": [
                {"field": "name", "op": "eq", "values": ["文書 3"]},
                {"field": "type", "op": "eq", "values": ["effect"]},
                {"field": "extra", "op": "eq", "values": ["x"]},
            ]
        },
        format="json",
    )
    # 検証
    assert not checked.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(checked.data, "items"))] == [
        "doc-1",
        "doc-2",
        "doc-3",
    ]
    notes = strings(checked.data["notes"])
    assert [note for note in notes if note.startswith("doc-1:")] == []
    second = [note for note in notes if note.startswith("doc-2:")]
    assert len(second) == 1
    assert "'effect' was expected" in second[0]
    third = [note for note in notes if note.startswith("doc-3:")]
    assert len(third) == 1
    assert "('extra' was unexpected)" in third[0]
    assert not filtered.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(filtered.data, "items"))] == ["doc-3"]


def test_normal_when_other_default_ref_moved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ほかの配信元の `default_ref` が進んで組み立て直しても、読み込み済みのワークツリーを再び読み込まない（正常系）。"""
    # 準備
    sample = make_source("sample")
    extra = make_source("extra")
    worktree = add_worktree(sample.folder, "y")
    env = make_server(sample, extra)
    caplog.set_level(logging.INFO)
    in_worktree = {"cwd": str(sample.folder), "worktree": str(worktree), "format": "json"}
    in_extra = {
        "cwd": str(extra.folder),
        "source": "extra",
        "filter": DOC_1,
        "format": "json",
    }
    before = env.call("search_docs", **in_worktree)
    env.call("search_docs", **in_extra)
    commit_all(extra.folder, {"docs/doc-1.yaml": sample_doc_text("doc-1", "変更後の名前")})
    # 実行
    moved = env.call("search_docs", **in_extra)
    after = env.call("search_docs", **in_worktree)
    # 検証
    assert dig(moved.data, "items", 0, "values", "name") == "変更後の名前"
    assert len(loaded_logs(caplog, worktree)) == 1
    assert [dig(item, "id") for item in as_yaml_list(before.data["items"])] == ["doc-1", "doc-2"]
    assert after.data["items"] == before.data["items"]


def test_normal_when_worktree_schema_ref_target_changed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """種類のスキーマの `$ref` の参照先のファイルのみを変更しても、次の呼び出しで変更後のスキーマを使用する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": NAME_REF_SCHEMA,
            "schemas/common.schema.yaml": NAME_COMMON_SCHEMA,
        }
    )
    source = make_source("sample", files)
    worktree = add_worktree(source.folder, "y")
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "worktree": str(worktree),
        "filter": DOC_1,
        "view": "full",
        "format": "json",
    }
    # 実行
    before = env.call("search_docs", **arguments)
    (worktree / "schemas" / "common.schema.yaml").write_text(
        NAME_COMMON_SCHEMA + "    maxLength: 1\n", encoding="utf-8"
    )
    after = env.call("search_docs", repeat_seen=True, **arguments)
    # 検証
    assert not before.is_error
    assert [
        note for note in strings(before.data.get("notes", [])) if note.startswith("doc-1:")
    ] == []
    violations = [note for note in strings(after.data["notes"]) if note.startswith("doc-1:")]
    assert len(violations) == 1
    assert "'文書 1' is too long" in violations[0]


def test_normal_when_committed_after_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    commit_all: Callable[..., str],
    sample_doc_text: Callable[..., str],
) -> None:
    """ファイルの内容が変わらずに commit が進んだ後も、新しい commit の日時を返却する（正常系）。"""
    # 準備
    source = make_source("sample", date="2026-01-05T00:00:00+00:00")
    worktree = add_worktree(source.folder, "x")
    (worktree / "docs" / "doc-1.yaml").write_text(
        sample_doc_text("doc-1", "ワークツリーの名前"), encoding="utf-8"
    )
    env = make_server(source)
    arguments = {
        "cwd": str(source.folder),
        "worktree": str(worktree),
        "filter": DOC_1,
        "fields": ["updated"],
        "format": "json",
    }
    # 実行
    before = env.call("search_docs", **arguments)
    commit_all(worktree, {}, date="2026-01-15T00:00:00+00:00")
    after = env.call("search_docs", **arguments)
    # 検証
    updated = str(dig(after.data, "items", 0, "values", "updated"))
    assert datetime.fromisoformat(updated) == datetime.fromisoformat("2026-01-15T00:00:00+00:00")
    version = dig(before.data, "items", 0, "values", "version")
    assert dig(after.data, "items", 0, "values", "version") == version


def test_normal_when_schema_ref_unresolvable(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """スキーマの参照先が無い文書も返し、解決できなかった参照を notes で知らせる（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "schemas/sample.schema.yaml": MISSING_REF_SCHEMA,
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", entries=ENTRIES),
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), filter=DOC_1, format="json")
    # 検証
    notes = " ".join(strings(dig(result.data, "notes")))
    assert not result.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == ["doc-1"]
    assert "doc-1:" in notes
    assert MISSING_REF in notes
    assert "schemas/sample.schema.yaml" in notes


# ワークツリーの読み込みを待つ間に、同じ呼び出しを送り直す回数と間隔
LOADING_RETRIES = 30
LOADING_RETRY_SEC = 1


def _call_until_loaded(env: ServerEnv, **arguments: object) -> ToolResult:
    """読み込み中のエラーでなくなるまで、同じ `search_docs` を間を空けて送り直す。"""
    result = env.call("search_docs", **arguments)
    for _ in range(LOADING_RETRIES):
        if "WorktreeLoadingError" not in result.text:
            return result
        time.sleep(LOADING_RETRY_SEC)
        result = env.call("search_docs", **arguments)
    return result


def test_normal_when_new_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """サーバーの起動後に作ったワークツリーを 1 回だけ読み込み、2 回目以降の呼び出しは読み込んだ内容で返却する（正常系）。"""
    # 準備
    extra = {
        f"docs/extra-{index}.yaml": sample_doc_text(f"extra-{index}", "追加")
        for index in range(500)
    }
    source = make_source("sample", sample_file_set(**extra))
    env = make_server(source)
    worktree = add_worktree(source.folder, "y")
    (worktree / "docs" / "doc-1.yaml").write_text(
        sample_doc_text("doc-1", "ワークツリーの名前"), encoding="utf-8"
    )
    caplog.set_level(logging.INFO)
    common = {"cwd": str(source.folder), "worktree": str(worktree)}
    wait_sec = env.handlers.terminal.timeouts.source_load_sec
    # 実行
    timings: list[float] = []
    started = time.monotonic()
    ids = env.call("search_docs", view="ids", **common)
    timings.append(time.monotonic() - started)
    started = time.monotonic()
    summary = env.call("search_docs", view="summary", **common)
    timings.append(time.monotonic() - started)
    started = time.monotonic()
    full = env.call("search_docs", view="full", filter=DOC_1, **common)
    timings.append(time.monotonic() - started)
    logs_after_three = loaded_logs(caplog, worktree)
    (worktree / "docs" / "doc-2.yaml").write_text(
        sample_doc_text("doc-2", "書き換えた名前"), encoding="utf-8"
    )
    changed = env.call(
        "search_docs",
        view="full",
        filter={"field": "id", "op": "eq", "values": ["doc-2"]},
        **common,
    )
    # 検証
    assert [ids.is_error, summary.is_error, full.is_error] == [False, False, False]
    assert max(timings) < wait_sec
    assert len(logs_after_three) == 1
    assert "name: ワークツリーの名前" in full.text
    assert "name: 書き換えた名前" in changed.text


def test_error_when_worktree_loading(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_doc_text: Callable[..., str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ワークツリーの読み込みが待ちの上限までに終了しなければ、読み込みを続けたまま読み込み中である旨を返却する（異常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source, settings_extra="timeouts: {source_load_sec: 1}\n")
    worktree = add_worktree(source.folder, "y")
    (worktree / "docs" / "doc-1.yaml").write_text(
        sample_doc_text("doc-1", "ワークツリーの名前"), encoding="utf-8"
    )
    put_git(tmp_path / "bin", f'case "$PWD" in "{worktree}"*) sleep 3;; esac', monkeypatch)
    caplog.set_level(logging.INFO)
    arguments = {
        "cwd": str(source.folder),
        "worktree": str(worktree),
        "view": "summary",
        "filter": DOC_1,
    }
    # 実行
    started = time.monotonic()
    first = env.call("search_docs", **arguments)
    elapsed = time.monotonic() - started
    finished = time.monotonic()
    loaded = _call_until_loaded(env, **arguments)
    waited = time.monotonic() - finished
    # 検証
    assert first.is_error is True
    assert first.text.startswith(f"WorktreeLoadingError: {worktree} を読み込み中です")
    assert "時間を空けて同じ呼び出しを再実行してください" in first.text
    assert "文書 1" not in first.text
    assert elapsed < 3
    assert loaded.is_error is False
    assert "ワークツリーの名前" in loaded.text
    assert waited < 30
    assert len(loaded_logs(caplog, worktree)) == 1


def test_error_when_source_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """要求が指す配信元の行の読み込みが待ちの上限までに終了しなければ、読み込みを続けたまま読み込み中である旨を返却する（異常系）。"""
    # 準備
    source = make_source("sample")
    loading = make_loading_server(source, settings_extra="timeouts: {source_load_sec: 1}\n")
    env = loading.env
    arguments = {"cwd": str(source.folder), "source": "sample", "view": "summary"}
    # 実行
    started = time.monotonic()
    first = env.call("search_docs", **arguments)
    elapsed = time.monotonic() - started
    loading.finish()
    status = env.call_admin("status", format="json")
    second = env.call("search_docs", **arguments)
    # 検証
    assert first.is_error is True
    assert first.text.startswith(
        "SourceLoadingError: 配信元 sample を読み込み中です"
        "（上限 1 秒・設定のキー timeouts.source_load_sec）"
    )
    assert "時間を空けて同じ呼び出しを再実行してください" in first.text
    assert elapsed < 3
    assert status.data["loading"] is False
    assert second.is_error is False
    assert "文書 1" in second.text
    assert loading.order == ["sample"]


def test_error_when_unexpected(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`ProjectIndexError` でない例外を、例外の型と内容を持つ `isError` の応答にする（異常系）。"""
    # 準備
    source = make_source("sample")
    previous = run_git(source.folder, "rev-parse", "HEAD").strip()
    (source.folder / "docs" / "doc-3.yaml").write_text(
        "id: doc-3\nname: 文書 3\n", encoding="utf-8"
    )
    run_git(source.folder, "add", "-A")
    run_git(source.folder, "commit", "-m", "文書 3")
    env = make_server(source)
    put_git(
        tmp_path / "bin",
        'for arg in "$@"; do [ "$arg" = ls-tree ] && { echo "fatal: ls-tree failed" >&2; exit 128; }; done',
        monkeypatch,
    )
    caplog.set_level(logging.ERROR)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), ref=previous, view="summary")
    without_ref = env.call("search_docs", cwd=str(source.folder), view="summary")
    # 検証
    assert result.is_error is True
    assert result.text.startswith("UnexpectedError: GitError:")
    assert "ls-tree" in result.text
    assert "fatal: ls-tree failed" in result.text
    assert not result.text.startswith("Error executing tool")
    assert "ツールの処理に失敗した（search_docs）" in caplog.text
    assert "Traceback" in caplog.text
    assert without_ref.is_error is False
    assert "doc-3" in without_ref.text


def test_normal_when_disk_storage(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """disk の配信元はワークツリーに読み替えず、登録したフォルダの文書と文書の日時を返す（正常系）。"""
    # 準備（project-index のファイルは commit せず、ワークツリーは持たない）
    folder = git_repo({"README.md": "# company\n"}, name="company")
    stamped = sample_doc_text(
        "doc-1", "文書 1", created="2026-11-01T00:00:00+00:00", updated="2026-11-02T00:00:00+00:00"
    )
    write_files(folder, sample_file_set(**{"docs/doc-1.yaml": stamped}))
    worktree = add_worktree(folder, "x")
    company = SourceSpec(
        id="company",
        folder=folder,
        config=[folder / "project-index.yaml"],
        # disk の配信元はワークツリーを配信元のフォルダとみなさないため、配下も参照できるようにする
        scope_read=[folder / "**"],
        storage="disk",
    )
    env = make_server(company)
    # 実行
    result = env.call(
        "search_docs",
        cwd=str(worktree),
        source="company",
        view="full",
        fields=["id", "created", "updated"],
        format="json",
    )
    # 検証
    rows = {dig(item, "id"): item for item in as_yaml_list(dig(result.data, "items"))}
    assert not result.is_error
    assert {str(dig(item, "path")) for item in as_yaml_list(dig(result.data, "items"))} == {
        f"{folder}/docs/doc-1.yaml",
        f"{folder}/docs/doc-2.yaml",
    }
    assert str(dig(rows, "doc-1", "values", "created")).startswith("2026-11-01")
    assert str(dig(rows, "doc-1", "values", "updated")).startswith("2026-11-02")
    assert not as_yaml_object(dig(rows, "doc-2", "values")).get("created")
    assert not as_yaml_object(dig(rows, "doc-2", "values")).get("updated")


def test_error_when_ref_given_to_disk_source(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """disk の配信元への ref・worktree の指定を断る（異常系）。"""
    # 準備
    company = make_source("company", storage="disk")
    worktree = add_worktree(company.folder, "x")
    env = make_server(company)
    cwd = str(company.folder)
    # 実行
    by_ref = env.call("search_docs", cwd=cwd, source="company", ref="develop")
    by_worktree = env.call("search_docs", cwd=cwd, source="company", worktree=str(worktree))
    # 検証
    assert by_ref.is_error
    assert "company は disk の配信元のため ref を指定できません" in by_ref.text
    assert by_worktree.is_error
    assert "company は disk の配信元のため worktree を指定できません" in by_worktree.text


def test_normal_when_builtin_source_read(
    make_builtin_clone: Callable[[], Path],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    tmp_path: Path,
) -> None:
    """組み込みの配信元の基準の文書を、outside_scope: true と ID で必要な文書だけ返却する（正常系）。"""
    # 準備
    make_builtin_clone()
    sample = make_source("sample")
    env = make_server(sample)
    cwd = str(tmp_path)
    criteria = {
        "field": "id",
        "op": "eq",
        "values": ["flowchart-metadata-draft", "flowchart-metadata-related"],
    }
    # 実行
    part = env.call(
        "search_docs",
        cwd=cwd,
        source="project-index",
        outside_scope=True,
        filter=criteria,
        view="full",
    )
    refused = env.call("search_docs", cwd=cwd, source="project-index", filter=criteria)
    everything = env.call(
        "search_docs",
        cwd=str(sample.folder),
        source="*",
        outside_scope=True,
        view="ids",
        format="json",
    )
    # 検証
    assert not part.is_error
    assert part.text.splitlines()[0] == OUTSIDE_LINE
    draft = part.text.index("id: flowchart-metadata-draft\nname: 仮のメタデータの段階\n")
    related = part.text.index("id: flowchart-metadata-related\nname: 関連の候補\n")
    assert draft < related
    assert "flowchart-metadata-alias" not in part.text
    assert refused.is_error
    assert "SourceNotReadableError" in refused.text
    assert "outside_scope: true" in refused.text
    assert {str(dig(item, "id")) for item in as_yaml_list(dig(everything.data, "items"))} == {
        "doc-1",
        "doc-2",
    }


def test_normal_when_direct_commit_workplace(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
) -> None:
    """直コミットを呼べる作業場所から読む（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files={"rules/r1.yaml": "id: r1\nname: 規約 1\n"})
    commit_all(direct.develop, {"notes/d1.yaml": "id: d1\nname: develop だけの文書\n"})
    env = make_server(direct.spec)
    # 実行
    found = env.call(
        "search_docs", cwd=str(direct.local), source="sample", view="ids", format="json"
    )
    other = env.call("search_docs", cwd=str(direct.local), source="sample", worktree=str(direct.x))
    # 検証
    text = found.text
    assert not found.is_error, text
    assert "d1" in text
    assert "r1" in text
    assert other.is_error
    assert "コミットするブランチのワークツリーだけ" in other.text


def test_normal_when_schema_composition_keys(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """種類のスキーマの allOf・anyOf・oneOf と循環する $ref の先で定義したキーを項目として指し、絞り、数える（正常系）。"""
    # 準備
    source = make_source("sample", COMPOSITION_FILES)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    by_all_of = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "a.x", "op": "eq", "values": ["x1"]},
        view="ids",
        format="json",
    )
    by_top = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "top", "op": "eq", "values": ["t1"]},
        view="ids",
        format="json",
    )
    by_child = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "tree.children[].name", "op": "eq", "values": ["leaf"]},
        view="ids",
        format="json",
    )
    counted = env.call("search_docs", cwd=cwd, view="count", group_by="b.y", format="json")
    picked = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "c.z", "op": "exists"},
        order_by=[{"field": "tree.name"}],
        fields=["b.y", "c.z", "tree.name", "tree.children[].name"],
        format="json",
    )
    too_deep = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "tree.children[].children[].name", "op": "eq", "values": ["leaf"]},
    )
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(by_all_of.data, "items"))] == ["t1"]
    assert [dig(item, "id") for item in as_yaml_list(dig(by_top.data, "items"))] == ["t1"]
    assert [dig(item, "id") for item in as_yaml_list(dig(by_child.data, "items"))] == ["t1"]
    assert counted.data["groups"] == [
        {"value": "y1", "count": 1},
        {"value": "（なし）", "count": 1},
    ]
    assert not picked.is_error
    # 値が 1 つの項目は配列にせず返す
    assert dig(picked.data, "items", 0, "values", "tree.children[].name") == "leaf"
    # 同じ定義へ戻るより深いキーは使える項目にしない
    assert too_deep.is_error
    assert "InvalidArgumentError" in too_deep.text
    assert "tree.children[].children[].name" in too_deep.text


# 要求ごとの記録の行から、たどったファイルのキャッシュの件数を取り出す
SCANNED = re.compile(r"tool=search_docs .*scanned=(\d+)")


def _scanned_counts(caplog: pytest.LogCaptureFixture) -> list[int]:
    """search_docs の要求ごとの記録の行の scanned を、記録した順に返す。"""
    return [
        int(match.group(1))
        for record in caplog.records
        if (match := SCANNED.search(record.getMessage()))
    ]


def test_normal_when_many_worktrees_loaded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ほかのワークツリーを多く読んだ後も、要求の中でたどるキャッシュの件数が変わらない（正常系）。"""
    # 準備
    caplog.set_level(logging.INFO)
    docs = {
        f"docs/doc-{n:02d}.yaml": sample_doc_text(f"doc-{n:02d}", f"文書 {n}") for n in range(50)
    }
    source = make_source("sample", sample_file_set(**docs))
    worktrees = [add_worktree(source.folder, f"w{n:02d}") for n in range(30)]
    env = make_server(source)
    first, *others = worktrees
    # 実行
    env.call("search_docs", cwd=str(first), view="count")
    second = env.call("search_docs", cwd=str(first), view="count")
    rest = [env.call("search_docs", cwd=str(w), view="count") for w in others]
    last = env.call("search_docs", cwd=str(first), view="count")
    # 検証
    counts = _scanned_counts(caplog)
    assert not second.is_error
    assert not last.is_error
    assert not any(result.is_error for result in rest)
    assert counts[-1] == counts[1]


ASSETS_ROW = (
    "  - id: assets\n"
    "    paths: [assets/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "    metadata: {status: state}\n"
    "    search_exclude: {field: status, op: eq, values: [inactive]}\n"
)


def test_normal_when_search_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """行の search_exclude に該当する文書を既定の結果から除き、include_excluded のときだけ返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(ASSETS_ROW),
            "assets/a1.yaml": "id: a1\nname: 素材 1\nstate: active\n",
            "assets/a2.yaml": "id: a2\nname: 素材 2\nstate: inactive\n",
        }
    )
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    by_kind = {"field": "kind", "op": "eq", "values": ["assets"]}
    # 実行
    listed = env.call("search_docs", cwd=cwd, filter=by_kind, view="ids", format="json")
    by_id = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "id", "op": "eq", "values": ["a2"]},
        view="ids",
        format="json",
    )
    included = env.call(
        "search_docs",
        cwd=cwd,
        filter=by_kind,
        view="ids",
        include_excluded=True,
        format="json",
    )
    grouped = env.call(
        "search_docs", cwd=cwd, filter=by_kind, group_by="status", view="count", format="json"
    )
    # 検証
    assert [dig(item, "id") for item in objects(dig(listed.data, "items"))] == ["a1"]
    assert (listed.data["total_count"], listed.data["excluded_count"]) == (1, 1)
    assert any("include_excluded: true" in note for note in strings(dig(listed.data, "notes")))
    assert (
        by_id.data.get("items", []),
        by_id.data["total_count"],
        by_id.data["excluded_count"],
    ) == (
        [],
        0,
        1,
    )
    assert [
        (dig(item, "id"), item.get("excluded")) for item in objects(dig(included.data, "items"))
    ] == [
        ("a1", None),
        ("a2", True),
    ]
    assert grouped.data["groups"] == [{"value": "active", "count": 1}]


GAME_TAG = {"field": "tags", "op": "eq", "values": ["game"]}
N1 = {"field": "id", "op": "eq", "values": ["n1"]}
NOTES_DB_KIND = {"field": "kind", "op": "eq", "values": ["notes_db"]}
SQLITE_REF_NOTE = "SQLite の表の行（notes_db）は ref によらず今の内容を返しています"


def test_normal_when_sqlite_rows(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """SQLite の表を指す行の文書を、タグ・本文・用語で引く（正常系）。"""
    # 準備
    source = make_source("sample", sqlite_files())
    worktree = add_worktree(source.folder, "x")
    db = write_notes_db(source.folder)
    before = db.read_bytes()
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    tagged = env.call(
        "search_docs",
        cwd=cwd,
        filter=GAME_TAG,
        fields=["id", "kind", "name", "description"],
        format="json",
    )
    full = env.call("search_docs", cwd=cwd, filter=N1, view="full")
    by_term = env.call("search_docs", cwd=cwd, term="実況", format="json")
    by_body = env.call(
        "search_docs",
        cwd=cwd,
        filter={"field": "body", "op": "contains", "values": ["今日の目標 2"]},
        format="json",
    )
    in_worktree = env.call("search_docs", cwd=cwd, worktree=str(worktree), filter=N1, format="json")
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(tagged.data, "items"))] == ["n1"]
    assert dig(tagged.data, "items", 0, "values", "kind") == "notes_db"
    assert dig(tagged.data, "items", 0, "values", "name") == "ゲーム実況 1"
    assert dig(tagged.data, "items", 0, "values", "description") == "今日の目標 1"
    assert f'<document path="{db}" scope="full">' in full.text
    assert "title: ゲーム実況 1" in full.text
    assert [dig(item, "id") for item in as_yaml_list(dig(by_term.data, "items"))] == ["n1"]
    assert [dig(item, "id") for item in as_yaml_list(dig(by_body.data, "items"))] == ["n2"]
    assert [dig(item, "id") for item in as_yaml_list(dig(in_worktree.data, "items"))] == ["n1"]
    assert not (worktree / "data" / "notes.db").exists()
    assert db.read_bytes() == before


def test_normal_when_sqlite_file_changed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """アプリが SQLite の行を書き換えた後の次の取得で、読み込み直した行を返却する（正常系）。"""
    from project_index.features.documents import sqlite_rows as sqlite_rows_module
    from project_index.features.documents import sync as sync_module

    # 準備
    source = make_source("sample", sqlite_files())
    db = write_notes_db(source.folder, wal=True)
    env = make_server(source)
    cwd = str(source.folder)
    first = env.call("search_docs", cwd=cwd, filter=N1, view="full", session_id="s1")
    # 起動の後の裏の検査が開く接続を数えない
    env.wait_background()
    opened: list[object] = []
    original = sqlite_rows_module._connect

    def counting(path: Path) -> object:
        opened.append(path)
        return original(path)

    def no_inspect(
        source_root: Path, table: DocumentTable, index: int
    ) -> tuple[list[Violation], list[Violation]]:
        return [], []

    monkeypatch.setattr(sqlite_rows_module, "_connect", counting)
    # ファイルが変わった後に裏の検査（表と列の確認）が開く接続を数えない
    monkeypatch.setattr(sync_module, "inspect_table", no_inspect)
    unchanged = env.call("search_docs", cwd=cwd, filter=NOTES_DB_KIND, format="json")
    opened_unchanged = list(opened)
    writer = sqlite3.connect(db)
    writer.execute("UPDATE notes SET title = '書き換えた' WHERE id = 'n1'")
    writer.execute("INSERT INTO notes VALUES ('n3', '追加 1', '今日の目標 3', '[]', '[]')")
    writer.commit()
    writer.close()
    # 実行
    changed = env.call("search_docs", cwd=cwd, filter=NOTES_DB_KIND, format="json")
    again = env.call("search_docs", cwd=cwd, filter=N1, view="full", session_id="s1")
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(unchanged.data, "items"))] == ["n1", "n2"]
    assert opened_unchanged == []
    assert opened == [db]
    assert [
        (dig(item, "id"), dig(item, "values", "name"))
        for item in as_yaml_list(dig(changed.data, "items"))
    ] == [
        ("n1", "書き換えた"),
        ("n2", "雑談 1"),
        ("n3", "追加 1"),
    ]
    assert "title: ゲーム実況 1" in first.text
    assert "title: 書き換えた" in again.text
    assert "この会話で返却済み" not in again.text


def test_normal_when_sqlite_rows_with_ref(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
) -> None:
    """ref に過去のリビジョンを指定しても、SQLite の行は今のファイルの行を返却し、その旨を添える（正常系）。"""
    # 準備
    source = make_source("sample", sqlite_files())
    previous = commit_all(source.folder, {"docs/doc-3.yaml": "id: doc-3\nname: 文書 3\n"})
    commit_all(source.folder, {"docs/doc-4.yaml": "id: doc-4\nname: 文書 4\n"})
    write_notes_db(source.folder)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    with_ref = env.call("search_docs", cwd=cwd, ref=previous, filter=NOTES_DB_KIND, format="json")
    without_ref = env.call("search_docs", cwd=cwd, filter=NOTES_DB_KIND, format="json")
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(with_ref.data, "items"))] == ["n1", "n2"]
    assert SQLITE_REF_NOTE in contents(dig(with_ref.data, "notes"))
    assert [dig(item, "id") for item in as_yaml_list(dig(without_ref.data, "items"))] == [
        "n1",
        "n2",
    ]
    assert SQLITE_REF_NOTE not in strings(without_ref.data.get("notes", []))


R1 = {"field": "id", "op": "eq", "values": ["r1"]}
TOPIC_STAGING = {"field": "tags", "op": "eq", "values": ["topic:演出"]}
RANDOM = [{"field": "@random"}]


def _staging_files(sample_file_set: Callable[..., dict[str, str]], count: int) -> dict[str, str]:
    """タグ `topic:演出` を持つ文書 r1〜r{count} と、タグを持たない r7 の配信元のファイル一式を作る。"""
    docs = {
        f"docs/r{n}.yaml": f'id: r{n}\nname: 文書 {n}\ntags: ["topic:演出"]\n'
        for n in range(1, count + 1)
    }
    files = sample_file_set(**docs, **{"docs/r7.yaml": "id: r7\nname: 文書 7\n"})
    del files["docs/doc-1.yaml"], files["docs/doc-2.yaml"]
    return files


def _random_ids(seed: int, ids: list[str]) -> list[str]:
    """IF-2 の制約「無作為の並び」のハッシュの昇順に、配信元 sample の文書の ID を並べる。"""

    def digest(doc_id: str) -> str:
        return hashlib.sha256(f"{seed}\nsample\n{doc_id}".encode()).hexdigest()

    return sorted(ids, key=lambda doc_id: (digest(doc_id), doc_id))


def _all_pages(env: ServerEnv, **arguments: object) -> tuple[list[YamlValue], list[ToolResult]]:
    """next_cursor が無くなるまで取得し、返却した ID の並びと各ページの結果を返す。"""
    pages = [env.call("search_docs", **arguments)]
    while pages[-1].data.get("next_cursor"):
        pages.append(env.call("search_docs", cursor=pages[-1].data["next_cursor"], **arguments))
    return [
        dig(item, "id") for page in pages for item in as_yaml_list(dig(page.data, "items"))
    ], pages


def test_normal_when_random_order(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """order_by の @random で種から決定する順に並べ、種を省くとサーバーが決めた種を返却する（正常系）。"""
    # 準備
    source = make_source("sample", _staging_files(sample_file_set, 6))
    env = make_server(source)
    base = {"cwd": str(source.folder), "filter": TOPIC_STAGING, "format": "json"}
    random_7 = {**base, "order_by": RANDOM, "seed": 7, "limit": 2}
    staging = [f"r{n}" for n in range(1, 7)]
    # 実行
    first = env.call("search_docs", **random_7)
    again = env.call("search_docs", **random_7)
    all_ids, pages = _all_pages(env, **random_7)
    unseeded_ids, unseeded_pages = _all_pages(env, **base, order_by=RANDOM, limit=2)
    server_seed = dig(unseeded_pages[0].data, "seed")
    reseeded_ids, _ = _all_pages(env, **base, order_by=RANDOM, seed=server_seed, limit=2)
    other_seed = env.call(
        "search_docs", **{**random_7, "seed": 8}, cursor=first.data["next_cursor"]
    )
    random_count = env.call("search_docs", **base, order_by=RANDOM, seed=7, view="count")
    plain_count = env.call("search_docs", **base, view="count")
    random_groups = env.call(
        "search_docs", **base, order_by=RANDOM, seed=7, group_by="kind", view="count"
    )
    plain_groups = env.call("search_docs", **base, group_by="kind", view="count")
    plain = env.call("search_docs", **base)
    # 検証
    expected = _random_ids(7, staging)
    assert [dig(item, "id") for item in as_yaml_list(dig(first.data, "items"))] == expected[:2]
    assert (first.data["total_count"], first.data["seed"]) == (6, 7)
    assert [dig(item, "id") for item in as_yaml_list(dig(again.data, "items"))] == expected[:2]
    assert all_ids == expected
    assert len(pages) == 3
    assert isinstance(server_seed, int)
    assert all(dig(page.data, "seed") == server_seed for page in unseeded_pages)
    assert unseeded_ids == reseeded_ids == _random_ids(server_seed, staging)
    assert other_seed.is_error
    assert "InvalidArgumentError" in other_seed.text
    assert "cursor" in other_seed.text
    assert random_count.data["total_count"] == plain_count.data["total_count"] == 6
    assert random_groups.data["groups"] == plain_groups.data["groups"]
    assert "seed" not in plain.data
    assert [dig(item, "id") for item in as_yaml_list(dig(plain.data, "items"))] == staging


def test_normal_when_exclude_seen(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """exclude_seen でこの会話で本文を返却済みの文書を一覧・件数・集計から除く（正常系）。"""
    # 準備
    files = _staging_files(sample_file_set, 3)
    del files["docs/r7.yaml"]
    source = make_source("sample", files)
    env = make_server(source)
    cwd = str(source.folder)
    listing = {"cwd": cwd, "filter": TOPIC_STAGING, "exclude_seen": True, "format": "json"}
    full_one = {**listing, "view": "full", "limit": 1}
    # 実行
    env.call("search_docs", cwd=cwd, session_id="s1", filter=R1, view="full")
    second = env.call("search_docs", session_id="s1", view="summary", **listing)
    counted = env.call("search_docs", session_id="s1", view="count", **listing)
    grouped = env.call("search_docs", session_id="s1", group_by="kind", view="count", **listing)
    third = env.call("search_docs", session_id="s1", **full_one)
    fourth = env.call("search_docs", session_id="s1", cursor=third.data["next_cursor"], **full_one)
    fifth = env.call("search_docs", session_id="s1", view="full", **listing)
    env.call("search_docs", cwd=cwd, session_id="s3", filter=R1, view="full")
    third_s3 = env.call("search_docs", session_id="s3", **full_one)
    env.call("search_docs", cwd=cwd, session_id="s3", filter=R1, view="full", repeat_seen=True)
    fourth_s3 = env.call(
        "search_docs", session_id="s3", cursor=third_s3.data["next_cursor"], **full_one
    )
    other_session = env.call("search_docs", session_id="s2", view="summary", **listing)
    no_session = env.call("search_docs", view="summary", **listing)
    not_excluded = env.call(
        "search_docs", cwd=cwd, session_id="s1", filter=TOPIC_STAGING, format="json"
    )
    (source.folder / "docs" / "r1.yaml").write_text(
        'id: r1\nname: 変更後の文書 1\ntags: ["topic:演出"]\n', encoding="utf-8"
    )
    changed = env.call("search_docs", session_id="s1", view="summary", **listing)
    # 検証
    assert [dig(item, "id") for item in as_yaml_list(dig(second.data, "items"))] == ["r2", "r3"]
    assert (second.data["total_count"], second.data["seen_excluded_count"]) == (2, 1)
    assert any("exclude_seen を省くと" in note for note in strings(dig(second.data, "notes")))
    assert counted.data["total_count"] == 2
    assert grouped.data["groups"] == [{"value": "sample", "count": 2}]
    assert [dig(item, "id") for item in as_yaml_list(dig(third.data, "items"))] == ["r2"]
    assert "name: 文書 2" in third.text
    assert third.data["next_cursor"]
    assert [dig(item, "id") for item in as_yaml_list(dig(fourth.data, "items"))] == ["r3"]
    assert "name: 文書 3" in fourth.text
    assert not fifth.data.get("items")
    assert (fifth.data["total_count"], fifth.data["seen_excluded_count"]) == (0, 3)
    assert fourth_s3.is_error
    assert "InvalidArgumentError" in fourth_s3.text
    assert "cursor" in fourth_s3.text
    assert "1 ページ目から再取得" in fourth_s3.text
    for result in (other_session, no_session):
        assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == [
            "r1",
            "r2",
            "r3",
        ]
        assert "seen_excluded_count" not in result.data
    assert [dig(item, "id") for item in as_yaml_list(dig(not_excluded.data, "items"))] == [
        "r1",
        "r2",
        "r3",
    ]
    assert [dig(item, "id") for item in as_yaml_list(dig(changed.data, "items"))] == ["r1"]


def test_error_when_invalid_random_order(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """@random をほかのキーと並べた・@random でない並びの seed・範囲外の seed・group_by の @random を断る（異常系）。"""
    # 準備
    source = make_source("sample", _staging_files(sample_file_set, 3))
    env = make_server(source)
    base = {"cwd": str(source.folder), "session_id": "s1", "view": "full", "format": "json"}
    cases = [
        ("order_by", {"order_by": [*RANDOM, {"field": "id"}]}),
        ("seed", {"seed": 7}),
        ("seed", {"order_by": RANDOM, "seed": -1}),
        ("group_by", {"group_by": "@random"}),
    ]
    # 実行
    results = [(path, env.call("search_docs", **base, **case)) for path, case in cases]
    listed = env.call(
        "search_docs", cwd=str(source.folder), session_id="s1", exclude_seen=True, format="json"
    )
    # 検証
    for path, result in results:
        assert result.is_error
        assert "InvalidArgumentError" in result.text
        assert path in result.text
        assert "<document>" not in result.text
    assert "seen_excluded_count" not in listed.data


def test_normal_when_kind_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """除外した行の種類を条件に指すと、その種類の文書を返却せず、除外の理由を notes で知らせる（正常系）。"""
    # 準備
    partial = make_source("partial", partial_file_set())
    env = make_server(partial)
    # 実行
    result = env.call(
        "search_docs",
        cwd=str(partial.folder),
        source="partial",
        filter={"field": "kind", "op": "eq", "values": ["rules", "specs"]},
        view="ids",
        format="json",
    )
    # 検証
    assert not result.is_error
    assert [dig(item, "id") for item in as_yaml_list(dig(result.data, "items"))] == ["rule-1"]
    notes = [n for n in strings(dig(result.data, "notes")) if n.startswith("partial: 種類 specs ")]
    assert len(notes) == 1
    assert "documents[1].schema: " in contents(dig(notes, 0))


RELATED_SHRUNK_NOTE = (
    "related は参照先の ID と件数のみを返却しました。"
    'type・when・item は fields: ["related"] か trace_related で取得できます'
)
RELATED_ELEMENTS = [
    {"to": "doc-2", "type": "references", "when": "参照するとき"},
    {"to": "doc-2", "type": "requires", "when": "合わせるとき"},
    {"to": "doc-3", "type": "references", "when": "たどるとき"},
]


def _bullets(markdown: str, doc_id: str) -> list[str]:
    """`view: full` の Markdown から、文書の項目の箇条書きの行（本文の前の行）を返す。"""
    for match in re.finditer(r"<document[^>]*>\n(.*?)</document>", markdown, flags=re.S):
        lines = str(match.group(1)).split("\n\n", 1)[0].splitlines()
        if f"- id: {doc_id}" in lines:
            return lines
    return []


def _many_files(
    sample_file_set: Callable[..., dict[str, str]], sample_config_text: Callable[..., str]
) -> dict[str, str]:
    """300 字の本文と 45 要素の related を持つ records の要素 20 件の配信元 many のファイル一式を作る。"""
    when = "w" * 100
    rows: list[str] = []
    notes: dict[str, str] = {}
    for number in range(20):
        related = "".join(
            f"      - to: t{index % 5}\n        type: references\n"
            f"        when: {when}\n        item: items[{index}]\n"
            for index in range(45)
        )
        rows.append(f"  - path: n{number}.md\n    related:\n{related}")
        notes[f"notes/n{number}.md"] = "b" * 300 + "\n"
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(NOTES_ROWS, name="many"),
            "notes/files.yaml": "files:\n" + "".join(rows),
            **notes,
        }
    )
    return {name: text for name, text in files.items() if not name.startswith("docs/")}


def test_normal_when_related_shrunk(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    sample_doc_text: Callable[..., str],
) -> None:
    """既定の出力の related を参照先の ID と件数に縮め、fields: [related] の場合のみ要素の詳細を返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "docs/doc-1.yaml": sample_doc_text("doc-1", "文書 1", related=RELATED_ELEMENTS),
            "docs/doc-3.yaml": sample_doc_text("doc-3", "文書 3"),
        }
    )
    source = make_source("sample", files)
    many = make_source("many", _many_files(sample_file_set, sample_config_text))
    env = make_server(source, many)
    cwd = str(source.folder)
    # 実行
    summary = env.call("search_docs", cwd=cwd, view="summary")
    full = env.call("search_docs", cwd=cwd, view="full")
    detailed = env.call("search_docs", cwd=cwd, view="full", fields=["related"], format="json")
    excluded = env.call("search_docs", cwd=cwd, view="full", exclude_fields=["related"])
    as_json = env.call("search_docs", cwd=cwd, view="full", format="json")
    limited = env.call(
        "search_docs",
        cwd=str(many.folder),
        source="many",
        view="full",
        limit=20,
        max_chars=20000,
        format="json",
    )
    # 検証
    rows = {
        line.split("|")[1].strip(): line for line in summary.text.splitlines() if "| doc-" in line
    }
    assert "| related |" in summary.text
    assert rows["doc-1"].endswith("| doc-2, doc-3（3 件） |")
    assert rows["doc-2"].endswith("|  |")
    doc_1 = _bullets(full.text, "doc-1")
    assert "- related: doc-2, doc-3（3 件）" in doc_1
    assert not [line for line in doc_1 if "references" in line or "参照するとき" in line]
    assert not [line for line in _bullets(full.text, "doc-2") if line.startswith("- related:")]
    for result in (summary, full):
        assert result.text.count(f"> {RELATED_SHRUNK_NOTE}") == 1
    detailed_doc_1 = next(
        item for item in objects(dig(detailed.data, "items")) if dig(item, "id") == "doc-1"
    )
    assert dig(detailed_doc_1, "values", "related") == RELATED_ELEMENTS
    assert RELATED_SHRUNK_NOTE not in strings(detailed.data.get("notes") or [])
    assert not [line for line in _bullets(excluded.text, "doc-1") if line.startswith("- related:")]
    assert RELATED_SHRUNK_NOTE not in excluded.text
    json_doc_1 = next(
        item for item in objects(dig(as_json.data, "items")) if dig(item, "id") == "doc-1"
    )
    assert dig(json_doc_1, "values", "related") == ["doc-2", "doc-3"]
    assert dig(json_doc_1, "related_count") == 3
    assert dig(limited.data, "returned") == 20
    assert not limited.data.get("truncated")
    assert "next_cursor" not in limited.data
    assert all(
        dig(item, "values", "related") == ["t0", "t1", "t2", "t3", "t4"]
        and dig(item, "related_count") == 45
        for item in objects(dig(limited.data, "items"))
    )


CODE_ROW = (
    "  - id: code\n"
    "    paths: [code/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def _by_id(result: ToolResult) -> dict[str, YamlObject]:
    """検索の結果の文書を、ID をキーにした辞書にする（絶対パスは除く）。"""
    return {
        str(item["id"]): {key: value for key, value in item.items() if key != "path"}
        for item in objects(result.data["items"])
    }


def test_normal_when_same_content_in_other_worktree(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """内容が同じ文書は、別のワークツリーで解析した結果を使用し、変更した文書のみを解析する（正常系）。"""
    # 準備
    rows = "files:\n  - path: a.py\n    description: {}\n  - path: b.py\n  - path: c.py\n"
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(CODE_ROW),
            "schemas/files.schema.yaml": FILES_SCHEMA.read_text(encoding="utf-8"),
            "code/files.yaml": rows.format("処理 a"),
            "code/a.py": "a = 1\n",
            "code/b.py": "b = 1\n",
            "code/c.py": "c = 1\n",
        }
    )
    source = make_source("sample", files)
    x = add_worktree(source.folder, "x")
    y = add_worktree(source.folder, "y")
    write_files(
        y,
        {
            "docs/doc-1.yaml": sample_doc_text("doc-1", "変更後の名前"),
            "code/files.yaml": rows.format("変更後の処理 a"),
            "code/b.py": "b = 2\n",
        },
    )
    env = make_server(source)
    env.wait_background()
    caplog.set_level(logging.INFO)
    arguments = {"cwd": str(source.folder), "view": "full", "format": "json"}
    # 実行
    in_x = env.call("search_docs", worktree=str(x), **arguments)
    in_y = env.call("search_docs", worktree=str(y), **arguments)
    again = env.call("search_docs", worktree=str(x), **arguments)
    # 検証
    before, after = _by_id(in_x), _by_id(in_y)
    assert sorted(before) == ["code/a.py", "code/b.py", "code/c.py", "doc-1", "doc-2"]
    assert sorted(after) == sorted(before)
    assert "変更後の名前" in str(after["doc-1"])
    assert "変更後の処理 a" in str(after["code/a.py"])
    assert "b = 2" in str(after["code/b.py"])
    assert after["doc-2"] == before["doc-2"]
    assert after["code/c.py"] == before["code/c.py"]
    assert all(str(item["path"]).startswith(f"{y}/") for item in objects(in_y.data["items"]))
    counts = loaded_counts(caplog, source="sample", path=str(y))
    assert counts.rows == 1
    assert counts.parsed == 3
    assert counts.stored + counts.shared == 2
    assert again.data["items"] == in_x.data["items"]


# 照合で違いが出やすい文字列を 1 つずつ持つ文書と、どれも持たない文書
MATCH_DOCS = {
    "wide": {"description": "ＡＢＣ１２３ の仕様"},
    "upper": {"description": "ABC123 and Straße"},
    "lower": {"description": "abc123 と strasse"},
    "kana": {"description": "ｶﾞｲﾄﾞ の検索"},
    "kana-full": {"description": "ガイド の検"},
    "lines": {"description": "一行目\n二行目"},
    "percent": {"description": "100% の a_b"},
    "similar": {"description": "100 の axb"},
    "border": {"description": "前半", "tags": ["後半", "abc"]},
    "plain": {},
}
MATCH_WORDS = [
    ["ＡＢＣ"],
    ["abc"],
    ["ABC123"],
    ["ß"],
    ["ss"],
    ["ガイド"],
    ["ｶﾞ"],
    ["検"],
    ["検索"],
    ["一行目\n二行目"],
    ["0%"],
    ["a_b"],
    ["前半後半"],
    ["abc", "検"],
]
WORD_OPS = ["contains", "not_contains", "eq", "ne", "prefix", "suffix"]
MATCH_FIELDS = ["body", "*", "name"]
WORD_FILTERS: list[object] = [
    {"field": field, "op": op, "values": words, "case_sensitive": sensitive, "match": match}
    for field, op, words, sensitive in itertools.product(
        MATCH_FIELDS, WORD_OPS, MATCH_WORDS, (True, False)
    )
    for match in (("any", "all") if len(words) > 1 else ("any",))
]
PATTERN_FILTERS: list[object] = [
    {"field": field, "op": op, "values": [value], "case_sensitive": sensitive}
    for field, (op, value), sensitive in itertools.product(
        MATCH_FIELDS,
        [("regex", "abc[0-9]+"), ("regex", "^name: UP"), ("glob", "*abc*"), ("glob", "l*")],
        (True, False),
    )
]
_ABC = {"field": "body", "op": "contains", "values": ["abc"]}
_KANA = {"field": "*", "op": "contains", "values": ["検"]}
_BORDER = {"field": "tags", "op": "eq", "values": ["後半"]}
GROUP_FILTERS: list[object] = [
    *({"field": field, "op": "exists"} for field in MATCH_FIELDS),
    {"and": [_ABC, _BORDER]},
    {"or": [_ABC, _KANA]},
    {"not": _ABC},
    {"not": {"or": [_ABC, _KANA]}},
    {"and": [{"not": _KANA}, {"or": [_ABC, _BORDER]}]},
]


def _matches(run: ServerRun, filters: Sequence[object]) -> list[list[tuple[object, object]]]:
    """条件ごとに、返却された文書の ID と `@matches` を並び順のまま返す。"""
    found: list[list[tuple[object, object]]] = []
    for condition in filters:
        result = run.env.call(
            "search_docs",
            cwd=str(run.env.folders["sample"]),
            filter=condition,
            fields=["@matches"],
            format="json",
        )
        assert not result.is_error, result.text
        # 該当する文書が無い結果は `items` を持たない
        items = objects(result.data.get("items") or [])
        found.append([(item["id"], dig(item, "values", "@matches")) for item in items])
    return found


@pytest.mark.parametrize(
    "filters",
    [
        pytest.param(WORD_FILTERS, id="word"),
        pytest.param(PATTERN_FILTERS, id="pattern"),
        pytest.param(GROUP_FILTERS, id="group"),
    ],
)
def test_normal_when_narrowed_by_match_text(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    sample_config_text: Callable[..., str],
    sample_doc_text: Callable[..., str],
    tmp_path: Path,
    filters: list[object],
) -> None:
    """照合用の文字列で候補を絞っても、保存先を使用しない場合と同じ文書を同じ並び順で返却する（正常系）。"""
    # 準備
    docs = {
        f"docs/{name}.yaml": sample_doc_text(name, name.upper(), **values)
        for name, values in MATCH_DOCS.items()
    }
    schema = {"schemas/sample.schema.yaml": SAMPLE_SCHEMA}
    source = make_source("sample", {"project-index.yaml": sample_config_text(), **schema, **docs})
    (tmp_path / "unsaved" / PARSE_STORE).mkdir(parents=True)
    saved = start_run(source, state="saved")
    unsaved = start_run(source, state="unsaved")
    border = [{"field": "*", "op": "contains", "values": [word]} for word in ("前半", "前半後半")]
    # 実行
    narrowed = _matches(saved, filters)
    scanned = _matches(unsaved, filters)
    joined = _matches(saved, border)
    # 検証
    assert narrowed == scanned
    assert any(narrowed)
    assert [[doc_id for doc_id, _ in found] for found in joined] == [["border"], []]
    assert read_parse_store(saved.env.state_dir, "SELECT count(*) FROM parsed_documents") == [(10,)]


def test_normal_when_parse_result_deleted(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """読み込み済みの文書の解析結果が保存先に無くても、検索の結果から漏らさない（正常系）。"""
    # 準備
    doc = sample_doc_text("doc-1", "文書 1", description="固有の単語")
    source = make_source("sample", sample_file_set(**{"docs/doc-1.yaml": doc}))
    env = make_server(source)
    env.wait_background()
    arguments = {
        "cwd": str(source.folder),
        "filter": {"field": "body", "op": "contains", "values": ["固有の単語"]},
        "format": "json",
    }
    env.call("search_docs", **arguments)
    deleted = [
        read_parse_store(
            env.state_dir,
            f"DELETE FROM {table} WHERE instr(match_text, '固有の単語') > 0 RETURNING id",  # noqa: S608
        )
        for table in ("parsed_documents", "parsed_bodies")
    ]
    # 実行
    result = env.call("search_docs", **arguments)
    # 検証
    assert [len(rows) for rows in deleted] == [1, 1]
    assert [item["id"] for item in objects(result.data["items"])] == ["doc-1"]


def test_normal_when_other_source_loading(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ほかの配信元のワークツリーの読み込みが終了しない間も、待たずに返却する（正常系）。"""
    # 準備
    sample = make_source("sample")
    heavy = make_source("heavy")
    worktree = add_worktree(heavy.folder, "x")
    release = tmp_path / "release"
    reached = tmp_path / "reached"
    put_git(
        tmp_path / "bin",
        f'case "$PWD" in "{worktree}"*) touch "{reached}";'
        f' while [ ! -e "{release}" ]; do sleep 0.05; done;; esac',
        monkeypatch,
    )
    env = make_server(sample, heavy)
    env.wait_background()
    # 実行
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(
            env.call,
            "search_docs",
            cwd=str(heavy.folder),
            source="heavy",
            worktree=str(worktree),
            format="json",
        )
        try:
            wait_for(reached.exists, "heavy のワークツリーの読み込みが始まらなかった")
            found = env.call("search_docs", cwd=str(sample.folder), source="sample", format="json")
            finished_early = waiting.done()
        finally:
            release.touch()
        loaded = waiting.result(timeout=30)
    # 検証
    assert finished_early is False
    assert [item["id"] for item in objects(found.data["items"])] == ["doc-1", "doc-2"]
    assert not loaded.is_error
    assert [item["id"] for item in objects(loaded.data["items"])] == ["doc-1", "doc-2"]


def test_normal_when_parse_result_save_deferred(
    make_source: Callable[..., SourceSpec],
    start_run: Callable[..., ServerRun],
    add_worktree: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_doc_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """保存先のロックを取得できなくても、解放を待たずに全ての文書を返却し、解析結果は後から裏で保存する（正常系）。"""
    # 準備
    source = make_source("sample")
    worktree = add_worktree(source.folder, "x")
    write_files(
        worktree,
        {
            "docs/doc-1.yaml": sample_doc_text("doc-1", "変更後の文書 1"),
            "docs/doc-2.yaml": sample_doc_text("doc-2", "変更後の文書 2"),
        },
    )
    caplog.set_level(logging.INFO)
    first = start_run(source, interval=0.05)
    first.env.wait_background()
    arguments = {
        "cwd": str(source.folder),
        "worktree": str(worktree),
        "view": "full",
        "format": "json",
    }
    count = "SELECT count(*) FROM parsed_files"
    # 実行
    with lock_parse_store(first.env.state_dir):
        before = first.env.call("search_docs", **arguments)
        locked = read_parse_store(first.env.state_dir, count)
    wait_for(
        lambda: read_parse_store(first.env.state_dir, count) == [(4,)],
        "解析結果が裏で保存されなかった",
    )
    first.stop()
    caplog.clear()
    second = start_run(source)
    after = second.env.call("search_docs", **arguments)
    # 検証
    assert not before.is_error
    assert [dig(item, "values", "name") for item in objects(before.data["items"])] == [
        "変更後の文書 1",
        "変更後の文書 2",
    ]
    assert locked == [(2,)]
    assert after.data["items"] == before.data["items"]
    counts = loaded_counts(caplog, source="sample", path=str(worktree))
    assert counts.rows == 1
    assert counts.parsed == 0


def test_normal_when_json_column_keys(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """構造を宣言した JSON 列内のキーで、絞り込み・数値の比較・並べ替え・集計・項目の指定をする（正常系）。"""
    # 準備
    source = make_source(
        "sample", json_notes_files(json_columns_row("notes_db", *JSON_COLUMNS.values()))
    )
    write_json_notes_db(source.folder)
    env = make_server(source)
    base = {"cwd": str(source.folder), "format": "json"}
    # 実行
    counted = env.call(
        "search_docs", **base, filter={"field": "stats.count", "op": "gte", "values": ["10"]}
    )
    by_project = env.call(
        "search_docs", **base, filter={"field": "stats.projects", "op": "eq", "values": ["talk"]}
    )
    by_issue = env.call(
        "search_docs", **base, filter={"field": "actions[].issue.number", "op": "exists"}
    )
    ordered = env.call(
        "search_docs",
        **base,
        filter=NOTES_DB_KIND,
        order_by=[{"field": "stats.count", "direction": "desc"}],
        fields=["stats.count"],
    )
    grouped = env.call(
        "search_docs", **base, filter=NOTES_DB_KIND, group_by="stats.projects", view="count"
    )
    by_tree = env.call(
        "search_docs",
        **base,
        filter={"field": "tree.children[].name", "op": "eq", "values": ["leaf"]},
    )
    by_menu = env.call(
        "search_docs",
        **base,
        filter={"field": "menu.children[].label", "op": "eq", "values": ["sub"]},
    )
    by_label = env.call(
        "search_docs", **base, filter={"field": "labels", "op": "eq", "values": ["draft"]}
    )
    # 検証
    assert not counted.is_error
    assert [dig(item, "id") for item in objects(counted.data["items"])] == ["n2"]
    assert counted.data.get("notes", []) == []
    assert [dig(item, "id") for item in objects(by_project.data["items"])] == ["n2"]
    assert [dig(item, "id") for item in objects(by_issue.data["items"])] == ["n1"]
    assert [
        (dig(item, "id"), dig(item, "values", "stats.count"))
        for item in objects(ordered.data["items"])
    ] == [("n3", "many"), ("n2", 10), ("n1", 9)]
    assert grouped.data["groups"] == [
        {"value": "game", "count": 2},
        {"value": "talk", "count": 1},
        {"value": "（なし）", "count": 1},
    ]
    assert [dig(item, "id") for item in objects(by_tree.data["items"])] == ["n1"]
    assert [dig(item, "id") for item in objects(by_menu.data["items"])] == ["n1"]
    assert [dig(item, "id") for item in objects(by_label.data["items"])] == ["n1"]


@pytest.mark.parametrize(
    ("arguments", "path", "field"),
    [
        pytest.param(
            {"filter": {"field": "stats.cnt", "op": "exists"}},
            "filter.field",
            "stats.cnt",
            id="filter",
        ),
        pytest.param(
            {"order_by": [{"field": "stats.cnt"}]}, "order_by[0].field", "stats.cnt", id="order-by"
        ),
        pytest.param({"group_by": "stats.cnt"}, "group_by", "stats.cnt", id="group-by"),
        pytest.param(
            {"filter": {"field": "labels.name", "op": "exists"}},
            "filter.field",
            "labels.name",
            id="undeclared-column",
        ),
        pytest.param(
            {"filter": {"field": "tree.label", "op": "exists"}},
            "filter.field",
            "tree.label",
            id="other-column",
        ),
    ],
)
def test_error_when_json_column_key_undeclared(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    arguments: YamlObject,
    path: str,
    field: str,
) -> None:
    """JSON 列の宣言に無いキーと、構造を宣言していない列内のキーを、知らない項目として断る（異常系）。"""
    # 準備
    source = make_source(
        "sample", json_notes_files(json_columns_row("notes_db", *JSON_COLUMNS.values()))
    )
    write_json_notes_db(source.folder)
    env = make_server(source)
    # 実行
    result = env.call("search_docs", cwd=str(source.folder), **arguments)
    # 検証
    assert result.is_error
    assert "InvalidArgumentError" in result.text
    assert path in result.text
    assert f"知らない項目です（{field}）" in result.text
    assert "describe(source, kind)" in result.text


@pytest.mark.parametrize(
    ("cwd", "worktree", "reason"),
    [
        pytest.param("{root}", "bug/foo", "絶対パスではありません", id="relative"),
        pytest.param("{root}", "~/x", "絶対パスではありません", id="home"),
        pytest.param("{root}", "{x}/nope/foo", "存在しません", id="missing-in-worktree"),
        pytest.param(
            "{root}", "{root}/.claude/worktrees/none", "存在しません", id="missing-worktree"
        ),
        pytest.param("{local}", "bug/foo", "絶対パスではありません", id="relative-from-local"),
        pytest.param("{local}", "{x}/nope/foo", "存在しません", id="missing-from-local"),
    ],
)
def test_error_when_worktree_path_invalid(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
    cwd: str,
    worktree: str,
    reason: str,
) -> None:
    """絶対パスでない・存在しない worktree を、ほかのワークツリーに読み替えずに断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files={"rules/r1.yaml": "id: r1\nname: 規約 1\n"})
    env = make_server(direct.spec)
    monkeypatch.chdir(direct.x)
    paths = {"root": direct.spec.folder, "local": direct.local, "x": direct.x}
    given = worktree.format_map(paths)
    # 実行
    result = env.call(
        "search_docs", cwd=cwd.format_map(paths), source="sample", worktree=given, view="ids"
    )
    # 検証
    assert result.is_error
    assert result.text.startswith("WorktreeNotMatchedError")
    assert given in result.text
    assert reason in result.text
    assert "絶対パスを指定してください" in result.text
    assert "r1" not in result.text
