from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from jsonschema import Draft202012Validator

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.types import ExcludedRow
from project_index.features.sources import config_check as config_check_module
from project_index.features.sources import row_check as row_check_module
from project_index.features.sources.config_check import (
    ConfigViolations,
    check_source_config,
    commit_reader,
    excluded_rows,
    ref_reader,
    validate_source_config,
    validate_steps,
)
from project_index.features.sources.row_check import seed_schema_results, take_schema_results
from project_index.features.sources.schema_ref import RefSchema, SchemaRef
from project_index.features.sources.temporary import TemporaryViolation
from project_index.features.sources.types import (
    SourceConfig,
)
from project_index.integrations.git import GitError
from project_index.shared.errors import Violation
from project_index.shared.narrowing import as_yaml_list
from tests.conftest import dig
from tests.unit.project_index.conftest import git_timeout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from project_index.shared.json_types import YamlObject, YamlValue

RULE_SCHEMA = "title: rule\ntype: object\n"


def _config_value(**overrides: YamlValue) -> YamlObject:
    """検証を通る最小の配信元の設定の値を返す。"""
    value: YamlObject = {
        "name": "sample",
        "documents": [
            {
                "id": "rules",
                "paths": ["docs/rule/*.yaml"],
                "schema": "schemas/rule.schema.yaml",
            }
        ],
    }
    value.update(overrides)
    return value


@pytest.fixture
def source_root(tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]) -> Path:
    """スキーマのファイルを持つ配信元のフォルダを返す。"""
    root = tmp_path / "root"
    write_files(root, {"schemas/rule.schema.yaml": RULE_SCHEMA})
    return root


def test_validate_source_config(source_root: Path) -> None:
    """違反が無い（正常系）。"""
    # 準備
    value = _config_value()
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result == []


def test_validate_source_config_when_required_missing(source_root: Path) -> None:
    """必須のキーが無い（正常系）。"""
    # 準備
    value = _config_value(documents=[{"id": "rules", "schema": "schemas/rule.schema.yaml"}])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result == [Violation(path="documents[0].paths", rule="必須のキーが無い")]


def test_validate_source_config_when_unknown_key(source_root: Path) -> None:
    """表に無いキー（正常系）。"""
    # 準備
    value = _config_value(mcp={})
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [(v.path, v.rule) for v in result] == [("mcp", "知らないキー")]


def test_validate_source_config_when_duplicate_id(source_root: Path) -> None:
    """行の ID が重なる（正常系）。"""
    # 準備
    row: YamlObject = {
        "id": "a",
        "paths": ["docs/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
    }
    value = _config_value(documents=[row, dict(row)])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == ["documents[1].id"]


def test_validate_source_config_when_dangling_reference(source_root: Path) -> None:
    """無い ID を指す（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "paths": ["docs/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
        "validators": ["nope"],
    }
    value = _config_value(documents=[row], validators=[])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [(v.path, v.rule) for v in result] == [("documents[0].validators[0]", "存在しない ID")]


def test_validate_source_config_when_schema_missing(source_root: Path) -> None:
    """スキーマのファイルが無い（正常系）。"""
    # 準備
    row: YamlValue = {"id": "rules", "paths": ["docs/*.yaml"], "schema": "schemas/none.yaml"}
    value = _config_value(documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == ["documents[0].schema"]


def test_validate_source_config_when_schema_broken(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """スキーマのファイルを YAML として読み込めない（正常系）。"""
    # 準備
    root = tmp_path / "root"
    write_files(root, {"schemas/rule.schema.yaml": "a: [\n"})
    value = _config_value()
    # 実行
    result = validate_source_config(value, root=root, exclusion_check=search_exclude_violations)
    # 検証
    assert [v.path for v in result] == ["documents[0].schema"]
    assert result[0].rule.startswith("スキーマを YAML として読み込めない:")


SPEC_ROW: YamlObject = {
    "id": "specs",
    "paths": ["docs/spec/*.yaml"],
    "schema": "schemas/spec.schema.yaml",
}


@pytest.fixture
def broken_spec_root(tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]) -> Path:
    """`schemas/spec.schema.yaml` を YAML として読み込めない配信元のフォルダを返す。"""
    root = tmp_path / "root"
    write_files(
        root, {"schemas/rule.schema.yaml": RULE_SCHEMA, "schemas/spec.schema.yaml": "a: [\n"}
    )
    return root


def test_check_source_config_when_row_violation(broken_spec_root: Path) -> None:
    """行に閉じる違反だけ（正常系）。"""
    # 準備
    value = _config_value()
    as_yaml_list(value["documents"]).append(dict(SPEC_ROW))
    # 実行
    result = check_source_config(
        value, root=broken_spec_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result.source == ()
    assert list(result.rows) == [1]
    assert [v.path for v in result.rows[1]] == ["documents[1].schema"]


def test_check_source_config_when_source_violation(broken_spec_root: Path) -> None:
    """配信元に及ぶ違反（正常系）。"""
    # 準備
    value = _config_value()
    as_yaml_list(value["documents"]).append(dict(SPEC_ROW))
    as_yaml_list(value["documents"]).append(dict(SPEC_ROW))
    # 実行
    result = check_source_config(
        value, root=broken_spec_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert "documents[2].id" in [v.path for v in result.source]


def test_check_source_config_when_schema_violation(source_root: Path) -> None:
    """スキーマの違反は全て配信元に及ぶ（正常系）。"""
    # 準備
    value = _config_value(documents=[{"id": "rules", "schema": "schemas/rule.schema.yaml"}])
    # 実行
    result = check_source_config(value, root=source_root, exclusion_check=search_exclude_violations)
    # 検証
    assert result.rows == {}
    assert [v.path for v in result.source] == ["documents[0].paths"]


def test_excluded_rows() -> None:
    """行に閉じる違反の行（正常系）。"""
    # 準備
    value = _config_value()
    as_yaml_list(value["documents"]).append(dict(SPEC_ROW))
    violations = ConfigViolations(
        source=(),
        rows={
            1: (Violation(path="documents[1].schema", rule="スキーマを YAML として読み込めない"),)
        },
    )
    # 実行
    result = excluded_rows(value, violations)
    # 検証
    assert result == (
        ExcludedRow(
            index=1,
            kind="specs",
            errors=("documents[1].schema: スキーマを YAML として読み込めない",),
        ),
    )


def test_excluded_rows_when_source_violation() -> None:
    """配信元に及ぶ違反があれば除外しない（正常系）。"""
    # 準備
    value = _config_value()
    as_yaml_list(value["documents"]).append(dict(SPEC_ROW))
    violations = ConfigViolations(
        source=(Violation(path="documents[2].id", rule="ID が重なる"),),
        rows={
            1: (Violation(path="documents[1].schema", rule="スキーマを YAML として読み込めない"),)
        },
    )
    # 実行
    result = excluded_rows(value, violations)
    # 検証
    assert result == ()


def test_validate_source_config_when_body_file_without_records(source_root: Path) -> None:
    """`records` の無い行が `body_file` を持つ（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "paths": ["docs/rule/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
        "body_file": "body",
    }
    value = _config_value(documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [(v.path, v.rule) for v in result] == [
        ("documents[0].body_file", "records と一緒に記載してください")
    ]


def test_validate_source_config_when_write_dates(source_root: Path) -> None:
    """`write_dates` の型（正常系）。"""
    # 準備
    row: YamlObject = {
        "id": "rules",
        "paths": ["docs/rule/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
    }
    valid = _config_value(documents=[{**row, "write_dates": False}])
    invalid = _config_value(documents=[{**row, "write_dates": "no"}])
    # 実行
    valid_result = validate_source_config(
        valid, root=source_root, exclusion_check=search_exclude_violations
    )
    invalid_result = validate_source_config(
        invalid, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert valid_result == []
    assert [v.path for v in invalid_result] == ["documents[0].write_dates"]


def test_validate_source_config_when_outside_root(source_root: Path) -> None:
    """配信元の外を指す（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "paths": ["../x/*.md"],
        "schema": "schemas/rule.schema.yaml",
    }
    value = _config_value(documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == ["documents[0].paths[0]"]


def test_validate_source_config_when_exclude_has_slash(source_root: Path) -> None:
    """除外の名前に `/` を含む値を許す（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "paths": ["docs/rule/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
        "exclude": ["a/README.md"],
    }
    value = _config_value(documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result == []


def test_validate_source_config_when_legacy_keys(source_root: Path) -> None:
    """前の形式のキー（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "type": "yaml",
        "paths": ["docs/rule/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
        "defaults": [{"paths": ["a/**"], "tags": ["x"]}],
        "metadata": {"name": {"type": "ref", "field": "title"}},
    }
    value = _config_value(documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    by_path = {v.path: v.rule for v in result}
    assert by_path["documents[0].type"] == "知らないキー"
    assert by_path["documents[0].defaults"] == "知らないキー"
    assert "documents[0].metadata.name" in by_path


def test_validate_source_config_when_tag_master(
    source_root: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> None:
    """タグのマスターを書いた（正常系）。"""
    # 準備
    write_files(source_root, {"tags.yaml": "python: Python の規約\n"})
    value = _config_value(tags="tags.yaml")
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [(v.path, v.rule) for v in result] == [("tags", "知らないキー")]


def test_source_schema_json() -> None:
    """配布のファイルと一致する（正常系）。"""
    # 準備
    from project_index.features.sources.config_check import source_schema_json

    distributed = Path(__file__).resolve().parents[5] / "schemas" / "project-index.schema.json"
    command = (
        'uv run python -c "from project_index.features.sources.service import source_schema_json; '
        "print(source_schema_json(), end='')\" > schemas/project-index.schema.json"
    )
    # 実行
    result = source_schema_json()
    # 検証
    assert result == distributed.read_text(encoding="utf-8"), (
        f"schemas/project-index.schema.json が正本のスキーマとずれています。書き直すには: {command}"
    )


def test_source_schema_json_when_metadata() -> None:
    """新しい形式の documents の行（正常系）。"""
    # 準備
    from project_index.features.sources.config_check import source_schema_json

    schema = json.loads(source_schema_json())
    # 実行
    row = schema["properties"]["documents"]["items"]
    # 検証
    assert "type" not in row["properties"]
    assert "defaults" not in row["properties"]
    assert row["properties"]["metadata"]["additionalProperties"]["type"] == "string"
    assert row["properties"]["alias_type"]["enum"] == [
        "term",
        "doc",
        "command",
        "url",
        "skill",
        "tool",
        "path",
        "env",
        "avoid",
    ]
    assert row["required"] == ["id"]
    assert row["properties"]["sqlite"]["required"] == ["file", "table", "columns"]
    sqlite = dig(cast("YamlObject", row), "properties", "sqlite")
    column = dig(sqlite, "properties", "columns", "items")
    assert dig(column, "properties", "json", "required") == ["schema"]


def test_validate_source_config_when_nav_filter(source_root: Path) -> None:
    """nav の auto の条件（正常系）。"""
    # 準備
    valid = _config_value(
        nav={
            "tabs": [
                {
                    "title": "mcp",
                    "items": [
                        {"auto": {"filter": {"field": "tags", "op": "eq", "values": ["mcp"]}}}
                    ],
                }
            ]
        }
    )
    invalid = _config_value(
        nav={
            "tabs": [
                {
                    "title": "mcp",
                    "items": [
                        {"auto": {"filter": {"field": "tags", "op": "like", "values": ["mcp"]}}}
                    ],
                }
            ]
        }
    )
    # 実行
    results = [
        validate_source_config(valid, root=source_root, exclusion_check=search_exclude_violations),
        validate_source_config(
            invalid, root=source_root, exclusion_check=search_exclude_violations
        ),
    ]
    # 検証
    assert results[0] == []
    assert len(results[1]) >= 1
    assert results[1][0].path.startswith("nav.tabs[0].items[0].auto.filter")


def test_validate_source_config_when_nav_folder_depth(source_root: Path) -> None:
    """nav の auto の folder_depth の範囲（正常系）。"""
    # 準備
    value = _config_value(
        nav={
            "tabs": [
                {
                    "title": "rules",
                    "items": [
                        {"auto": {"group_by": "@folder", "folder_depth": 1}},
                        {"auto": {"group_by": "@folder", "folder_depth": 0}},
                        {"auto": {"group_by": "@folder", "folder_depth": 1.5}},
                        {"auto": {"group_by": "@folder", "folder_depth": "2"}},
                        {"auto": {"group_by": "@folder", "folder_depth": True}},
                        {
                            "group": "g",
                            "items": [{"auto": {"group_by": "@folder", "folder_depth": -1}}],
                        },
                    ],
                }
            ]
        }
    )
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert sorted(violation.path for violation in result) == [
        "nav.tabs[0].items[1].auto.folder_depth",
        "nav.tabs[0].items[2].auto.folder_depth",
        "nav.tabs[0].items[3].auto.folder_depth",
        "nav.tabs[0].items[4].auto.folder_depth",
        "nav.tabs[0].items[5].items[0].auto.folder_depth",
    ]


def test_validate_source_config_when_cache_outside_converters(source_root: Path) -> None:
    """converters 以外の行の cache（異常系）。"""
    # 準備
    value = _config_value(
        validators=[{"id": "v", "run": ["python3", "scripts/v.py"], "cache": False}]
    )
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [violation.path for violation in result] == ["validators[0].cache"]


def test_validate_source_config_when_paths_outside_base(source_root: Path) -> None:
    """paths が基準のフォルダの外（正常系）。"""
    # 準備
    row: YamlValue = {
        "id": "rules",
        "paths": ["docs/*.yaml", "../outside/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
    }
    value = _config_value(paths_base="../..", documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [(v.path, v.rule) for v in result] == [
        ("documents[0].paths[1]", "配信元の外を指しています: ../outside/*.yaml")
    ]


def test_validate_source_config_when_paths_base_and_paths_invalid(source_root: Path) -> None:
    """paths_base と paths の違反を並べる（正常系）。"""
    # 準備
    (source_root / "sub").mkdir()
    row: YamlValue = {
        "id": "rules",
        "paths": ["docs/*.yaml", "../outside/*.yaml"],
        "schema": "schemas/rule.schema.yaml",
    }
    value = _config_value(paths_base="sub", documents=[row])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert sorted(v.path for v in result) == ["documents[0].paths[1]", "paths_base"]


def test_resolve_paths_base(tmp_path: Path) -> None:
    """上のフォルダを基準にする（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    config_root = repo / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    result = config_check_module.resolve_paths_base("../..", config_root, repo)
    # 検証
    assert result == (repo, [])


def test_resolve_paths_base_when_unset(tmp_path: Path) -> None:
    """省いた設定（正常系）。"""
    # 準備
    config_root = tmp_path / "a"
    config_root.mkdir()
    # 実行
    result = config_check_module.resolve_paths_base(None, config_root, None)
    # 検証
    assert result == (config_root, [])


def test_resolve_paths_base_when_below(tmp_path: Path) -> None:
    """設定ファイルのフォルダの下（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    config_root = repo / "a" / "b"
    (config_root / "sub").mkdir(parents=True)
    # 実行
    base, violations = config_check_module.resolve_paths_base("sub", config_root, repo)
    # 検証
    assert base == config_root
    assert [(v.path, v.rule) for v in violations] == [
        ("paths_base", "設定ファイルのフォルダかそれより上のフォルダを指してください: sub")
    ]


def test_resolve_paths_base_when_outside_repo(tmp_path: Path) -> None:
    """リポジトリの直下より上（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    config_root = repo / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    base, violations = config_check_module.resolve_paths_base("../../..", config_root, repo)
    # 検証
    assert base == config_root
    assert [(v.path, v.rule) for v in violations] == [
        ("paths_base", "リポジトリの外を指しています: ../../..")
    ]


def test_resolve_paths_base_when_not_git(tmp_path: Path) -> None:
    """Git の管理外はリポジトリの範囲を確かめない（正常系）。"""
    # 準備
    config_root = tmp_path / "x" / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    result = config_check_module.resolve_paths_base("../..", config_root, None)
    # 検証
    assert result == (tmp_path / "x", [])


def test_resolve_paths_base_when_missing(tmp_path: Path) -> None:
    """無いフォルダ（正常系）。"""
    # 準備
    config_root = tmp_path / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    _, violations = config_check_module.resolve_paths_base("../none", config_root, None)
    # 検証
    assert "フォルダがありません: ../none" in [v.rule for v in violations]


def test_validate_source_config_when_schema_checked_once(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じ内容のスキーマの検査を使い回す（正常系）。"""
    # 準備
    root = tmp_path / "root"
    valid = "title: checked-once-valid\ntype: object\n"
    broken = "title: checked-once-broken\ntype: 1\n"
    write_files(
        root,
        {
            "schemas/a.schema.yaml": valid,
            "schemas/b.schema.yaml": valid,
            "schemas/c.schema.yaml": broken,
            "schemas/d.schema.yaml": broken,
        },
    )
    value = _config_value(
        documents=[
            {"id": "a", "paths": ["a/*.yaml"], "schema": "schemas/a.schema.yaml"},
            {"id": "b", "paths": ["b/*.yaml"], "schema": "schemas/b.schema.yaml"},
            {"id": "c", "paths": ["c/*.yaml"], "schema": "schemas/c.schema.yaml"},
            {"id": "d", "paths": ["d/*.yaml"], "schema": "schemas/d.schema.yaml"},
        ]
    )
    calls: list[object] = []
    real = Draft202012Validator.check_schema

    def counting(cls: type[Draft202012Validator], schema: object, **kwargs: object) -> None:
        calls.append(schema)
        cast("Callable[..., None]", real)(schema, **kwargs)

    monkeypatch.setattr(Draft202012Validator, "check_schema", classmethod(counting))
    # 実行
    first = validate_source_config(value, root=root, exclusion_check=search_exclude_violations)
    second = validate_source_config(value, root=root, exclusion_check=search_exclude_violations)
    # 検証
    assert len(calls) == 2
    assert [v.path for v in first] == ["documents[2].schema", "documents[3].schema"]
    assert first[0].rule == first[1].rule
    assert [(v.path, v.rule) for v in second] == [(v.path, v.rule) for v in first]


def test_validate_source_config_when_search_exclude_invalid(source_root: Path) -> None:
    """既定の検索から除く条件の誤り（異常系）。"""
    # 準備
    row: YamlObject = {"paths": ["docs/rule/*.yaml"], "schema": "schemas/rule.schema.yaml"}
    value = _config_value(
        documents=[
            {
                **row,
                "id": "rules",
                "search_exclude": {"field": "status", "op": "like", "values": ["inactive"]},
            },
            {
                **row,
                "id": "notes",
                "search_exclude": {"field": "body", "op": "contains", "values": ["x"]},
            },
        ]
    )
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == [
        "documents[0].search_exclude.op",
        "documents[1].search_exclude.field",
    ]


def test_validate_source_config_when_search_exclude(source_root: Path) -> None:
    """既定の検索から除く条件を持つ行（正常系）。"""
    # 準備
    value = _config_value(
        documents=[
            {
                "id": "rules",
                "paths": ["docs/rule/*.yaml"],
                "schema": "schemas/rule.schema.yaml",
                "search_exclude": {"field": "status", "op": "eq", "values": ["inactive"]},
            }
        ]
    )
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result == []


_SQLITE: YamlObject = {
    "file": "data/notes.db",
    "table": "notes",
    "columns": [{"name": "id", "description": "ID"}, {"name": "title", "description": "タイトル"}],
}


def test_validate_source_config_when_sqlite(source_root: Path) -> None:
    """SQLite の表を指す行を paths と schema なしで受け付ける（正常系）。"""
    # 準備
    value = _config_value(documents=[{"id": "notes_db", "sqlite": _SQLITE}])
    # 実行
    violations = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    config = SourceConfig.model_validate(value)
    # 検証
    assert violations == []
    table = config.documents[0]
    assert table.sqlite is not None
    assert table.sqlite.limit == 1000
    assert table.paths == []
    assert table.is_writable is False


@pytest.mark.parametrize(
    ("row", "key"),
    [
        pytest.param({"sqlite": _SQLITE, "paths": ["docs/*.yaml"]}, "paths", id="paths"),
        pytest.param(
            {"sqlite": _SQLITE, "schema": "schemas/rule.schema.yaml"}, "schema", id="schema"
        ),
        pytest.param({"sqlite": _SQLITE, "records": "files"}, "records", id="records"),
        pytest.param({"sqlite": _SQLITE, "writable": True}, "writable", id="writable"),
        pytest.param({}, "sqlite", id="neither"),
    ],
)
def test_validate_source_config_when_sqlite_with_file_keys(
    source_root: Path, row: YamlObject, key: str
) -> None:
    """sqlite とファイルの行のキーを一緒に持つ行を違反にする（異常系）。"""
    # 準備
    value = _config_value(documents=[{"id": "notes_db", **row}])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == ["documents[0]"]
    assert key in result[0].rule


@pytest.mark.parametrize(
    ("override", "path"),
    [
        pytest.param({"limit": 0}, "documents[0].sqlite.limit", id="limit"),
        pytest.param({"columns": []}, "documents[0].sqlite.columns", id="columns"),
        pytest.param(
            {"columns": [{"name": "id", "type": "date", "description": "ID"}]},
            "documents[0].sqlite.columns[0].type",
            id="type",
        ),
        pytest.param({"file": "../x.db"}, "documents[0].sqlite.file", id="file"),
    ],
)
def test_validate_source_config_when_sqlite_invalid(
    source_root: Path, override: YamlObject, path: str
) -> None:
    """sqlite のキーの型と範囲を検証する（異常系）。"""
    # 準備
    value = _config_value(documents=[{"id": "notes_db", "sqlite": {**_SQLITE, **override}}])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == [path]


def _json_column_row(row_id: str, **column: YamlValue) -> YamlObject:
    """列 `stats` を 1 つ持つ SQLite の行を返す。"""
    columns: YamlValue = [{"name": "stats", "description": "統計", **column}]
    return {"id": row_id, "sqlite": {**_SQLITE, "columns": columns}}


def test_validate_source_config_when_json_column(source_root: Path) -> None:
    """JSON 列の構造の宣言を受け付ける（正常系）。"""
    # 準備
    declaration: YamlObject = {
        "$ref": "#/$defs/node",
        "$defs": {"node": {"properties": {"children": {"items": {"$ref": "#/$defs/node"}}}}},
    }
    value = _config_value(
        documents=[_json_column_row("notes_db", type="json", json={"schema": declaration})]
    )
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert result == []


@pytest.mark.parametrize(
    ("column", "path", "rule"),
    [
        pytest.param(
            {"type": "text", "json": {"schema": {}}},
            "json",
            "type が json の列だけに記載できます",
            id="text",
        ),
        pytest.param(
            {"json": {"schema": {}}},
            "json",
            "type が json の列だけに記載できます",
            id="type-omitted",
        ),
        pytest.param(
            {"type": "json", "json": {"schema": {"type": "count"}}},
            "json.schema",
            "スキーマが正しくありません",
            id="schema",
        ),
        pytest.param(
            {"type": "json", "json": {"schema": {"$ref": "#/$defs/none"}}},
            "json.schema",
            "$ref は宣言の $defs にある定義だけを指せます: #/$defs/none",
            id="missing-definition",
        ),
        pytest.param(
            {"type": "json", "json": {"schema": {"$ref": "other.yaml"}}},
            "json.schema",
            "$ref は宣言の $defs にある定義だけを指せます: other.yaml",
            id="file",
        ),
        pytest.param(
            {"type": "json", "json": {}}, "json.schema", "必須のキーが無い", id="schema-omitted"
        ),
        pytest.param(
            {"type": "json", "json": {"schema": []}}, "json.schema", "object", id="not-object"
        ),
        pytest.param(
            {"type": "json", "json": {"schema": {}, "extra": 1}},
            "json.extra",
            "知らないキー",
            id="unknown-key",
        ),
    ],
)
def test_validate_source_config_when_json_column_invalid(
    source_root: Path, column: YamlObject, path: str, rule: str
) -> None:
    """JSON 列の構造の誤った宣言を違反にする（異常系）。"""
    # 準備
    value = _config_value(documents=[_json_column_row("notes_db", **column)])
    # 実行
    result = validate_source_config(
        value, root=source_root, exclusion_check=search_exclude_violations
    )
    # 検証
    assert [v.path for v in result] == [f"documents[0].sqlite.columns[0].{path}"]
    assert rule in result[0].rule


def test_check_source_config_when_json_column_invalid(source_root: Path) -> None:
    """JSON 列の構造の誤った宣言の及ぶ範囲を分ける（異常系）。"""
    # 準備
    valid: YamlObject = {"id": "valid_db", "sqlite": _SQLITE}
    wrong_schema = _json_column_row("notes_db", type="json", json={"schema": {"type": "count"}})
    no_schema = _json_column_row("notes_db", type="json", json={})
    # 実行
    row_closed = check_source_config(
        _config_value(documents=[valid, wrong_schema]),
        root=source_root,
        exclusion_check=search_exclude_violations,
    )
    source_wide = check_source_config(
        _config_value(documents=[valid, no_schema]),
        root=source_root,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert row_closed.source == ()
    assert list(row_closed.rows) == [1]
    assert [v.path for v in source_wide.source] == ["documents[1].sqlite.columns[0].json.schema"]
    assert source_wide.rows == {}


@pytest.fixture
def fresh_checks(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """スキーマの検査の結果を空にし、`check_schema` に渡されたスキーマの並びを返す。"""
    monkeypatch.setattr(row_check_module, "_checked", {})
    monkeypatch.setattr(row_check_module, "_unsaved", {})
    calls: list[object] = []
    real = Draft202012Validator.check_schema

    def recording(schema: object) -> None:
        calls.append(schema)
        real(cast("Mapping[str, object]", schema))

    monkeypatch.setattr(Draft202012Validator, "check_schema", recording)
    return calls


def _violations(root: Path, *schemas: str) -> list[Violation]:
    """スキーマのファイルごとに 1 行を持つ設定を検証し、違反を返す。"""
    rows: list[YamlValue] = [
        {"id": f"row-{index}", "paths": [f"docs/{index}/*.yaml"], "schema": schema}
        for index, schema in enumerate(schemas)
    ]
    return validate_source_config(
        _config_value(documents=rows), root=root, exclusion_check=search_exclude_violations
    )


def _forget(monkeypatch: pytest.MonkeyPatch) -> None:
    """プロセスが保持しているスキーマの検査の結果を忘れさせる。"""
    monkeypatch.setattr(row_check_module, "_checked", {})


def test_seed_schema_results(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    fresh_checks: list[object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取り込んだスキーマは検査しない（正常系）。"""
    # 準備
    write_files(tmp_path, {"broken.schema.yaml": "type: 3\n", "ok.schema.yaml": "type: object\n"})
    first = _violations(tmp_path, "broken.schema.yaml")
    results = take_schema_results()
    _forget(monkeypatch)
    fresh_checks.clear()
    # 実行
    seed_schema_results(results)
    second = _violations(tmp_path, "broken.schema.yaml", "ok.schema.yaml")
    # 検証
    assert len(first) == 1
    assert second == first
    assert fresh_checks == [{"type": "object"}]


def test_seed_schema_results_when_quoted(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    fresh_checks: list[object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """型のみが違うスキーマに前の結果を使用しない（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {"date.schema.yaml": "title: 2026-01-02\n", "text.schema.yaml": "title: '2026-01-02'\n"},
    )
    before = _violations(tmp_path, "date.schema.yaml")
    results = take_schema_results()
    _forget(monkeypatch)
    # 実行
    seed_schema_results(results)
    after = _violations(tmp_path, "text.schema.yaml")
    # 検証
    assert len(before) == 1
    assert after == []
    assert len(fresh_checks) == 2


def test_commit_reader(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じファイルを 1 回のみ読む（正常系）。"""
    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    head = run_git(root, "rev-parse", "HEAD").strip()
    calls: list[str] = []
    real = config_check_module.read_file_at

    def recording(repo: Path, commit: str, path: str) -> str | None:
        calls.append(path)
        return real(repo, commit, path)

    monkeypatch.setattr(config_check_module, "read_file_at", recording)
    read = commit_reader(root, root, head)
    # 実行
    results = [read("a.yaml"), read("a.yaml"), read("none.yaml"), read("none.yaml")]
    # 検証
    assert results == ["a: 1\n", "a: 1\n", None, None]
    assert calls == ["a.yaml", "none.yaml"]


def test_ref_reader_when_temporary(monkeypatch: pytest.MonkeyPatch) -> None:
    """一時的に失敗した参照先を 1 回の組み立ての中で再度呼ばない（異常系）。"""
    # 準備
    calls: list[str] = []

    def read_schema_ref(ref: SchemaRef, **_kwargs: object) -> RefSchema:
        calls.append(ref.source)
        if ref.source == "slow":
            error = git_timeout("rev-parse", "--show-toplevel")
            raise error
        return RefSchema(schema={"title": "note"}, commit="c1")

    monkeypatch.setattr(config_check_module, "read_schema_ref", read_schema_ref)
    read = ref_reader(lambda _source_id: None)
    # 実行・検証
    with pytest.raises(GitError) as first:
        read(SchemaRef(source="slow", path="a.schema.yaml", ref="v1"))
    with pytest.raises(GitError) as second:
        read(SchemaRef(source="slow", path="b.schema.yaml", ref="v1"))
    found = read(SchemaRef(source="other", path="c.schema.yaml", ref="v1"))
    assert second.value is first.value
    assert found.schema == {"title": "note"}
    assert calls == ["slow", "other"]


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(
            {
                "schema": "schemas/slow.schema.yaml",
                "search_exclude": {"field": "id", "op": "eq", "values": ["a"]},
            },
            id="own_schema",
        ),
        pytest.param(
            {"schema": {"source": "slow", "path": "a.schema.yaml", "ref": "v1"}}, id="other_source"
        ),
    ],
)
def test_validate_steps_when_schema_temporary(tmp_path: Path, row: YamlObject) -> None:
    """スキーマの読み込みの時間切れを、行のみに及ぶ一時的な失敗にする（異常系）。"""
    # 準備
    value = _config_value(
        documents=[
            {"id": "slow", "paths": ["docs/slow/*.yaml"], **row},
            {"id": "rules", "paths": ["docs/rule/*.yaml"], "schema": "schemas/rule.schema.yaml"},
        ]
    )

    def read_text(relative: str) -> str | None:
        if relative == "schemas/slow.schema.yaml":
            error = git_timeout("show", relative)
            raise error
        return RULE_SCHEMA

    def read_ref(ref: SchemaRef) -> RefSchema:
        error = git_timeout("rev-parse", ref.source)
        raise error

    # 実行
    steps = validate_steps(
        value, read_text, read_ref, tmp_path, exclusion_check=search_exclude_violations
    )
    # 検証
    assert len(steps) == 1
    violation, scope = steps[0]
    assert isinstance(violation, TemporaryViolation)
    assert violation.path == "documents[0].schema"
    assert scope == 0
