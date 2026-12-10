from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest
from jsonschema import Draft202012Validator

from project_index.features.search.filters import search_exclude_violations
from project_index.features.settings.types import ExcludedRow, SourceDirectCommit
from project_index.features.sources import service as service_module
from project_index.features.sources.service import (
    ConfigViolations,
    assemble_source,
    assemble_values,
    check_scripts,
    check_source_config,
    compare_config_version,
    direct_commit_checks,
    entry_source_id,
    excluded_rows,
    load_source,
    load_source_at,
    source_worktree_branches,
    validate_source_config,
)
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.shared.errors import ValidationFailedError, Violation
from project_index.shared.narrowing import as_yaml_list

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from project_index.features.settings.types import SourceEntry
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


def test_check_scripts(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """全て実行できる（正常系）。"""
    # 準備
    write_files(tmp_path, {"scripts/c.py": "print('x')\n"})
    config = make_source_config(converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])])
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert result == []


def test_check_scripts_when_missing(
    tmp_path: Path, make_source_config: Callable[..., SourceConfig]
) -> None:
    """スクリプトが無い（正常系）。"""
    # 準備
    config = make_source_config(
        converters=[ScriptEntry(id="c", run=["python3", "scripts/none.py"])]
    )
    # 実行
    result = check_scripts(config, root=tmp_path)
    # 検証
    assert [v.path for v in result] == ["converters[0]"]
    assert "scripts/none.py" in result[0].rule


def test_compare_config_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """同じ・古い・新しい（正常系）。"""
    # 準備
    monkeypatch.setattr(service_module, "SOURCE_CONFIG_VERSION", "2")
    # 実行
    same = compare_config_version("2")
    older = compare_config_version("1")
    newer = compare_config_version("3")
    # 検証
    assert (same, older, newer) == ("same", "older", "newer")


@pytest.mark.parametrize(
    ("source_id", "files", "expected"),
    [
        pytest.param("given", {"a.yaml": "name: sample\n"}, "given", id="id"),
        pytest.param(
            None, {"a.yaml": "name: sample\n", "b.yaml": "name: local\n"}, "local", id="name"
        ),
        pytest.param(None, {}, None, id="missing"),
    ],
)
def test_entry_source_id(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_entry: Callable[..., SourceEntry],
    source_id: str | None,
    files: dict[str, str],
    expected: str | None,
) -> None:
    """id か、無ければ重ねた設定の name を返す（正常系）。"""
    # 準備
    write_files(tmp_path, files)
    entry = make_entry([str(tmp_path / "a.yaml"), str(tmp_path / "b.yaml")], source_id=source_id)
    # 実行・検証
    assert entry_source_id(entry) == expected


def test_load_source(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """配信する（正常系）。"""
    # 準備
    root = git_repo(sample_files)
    entry = make_entry(str(root / "project-index.yaml"))
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert served.id == "sample"
    assert served.is_git is True
    assert "rules" in served.schemas
    assert status.status == "serving"


def test_load_source_when_on_conflict(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """衝突したときのスクリプトを配信中の配信元に入れる（正常系）。"""
    # 準備
    files = {
        **sample_files,
        "project-index.yaml": sample_files["project-index.yaml"]
        + "direct_commit:\n  branch: develop\n  kinds: [rules]\n",
    }
    root = git_repo(files)
    direct_commit = SourceDirectCommit.model_validate({"on_conflict": {"command": ["notify"]}})
    entry = make_entry(str(root / "project-index.yaml"), direct_commit=direct_commit)
    # 実行
    served, _status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert served.direct_commit_on_conflict is not None
    assert served.direct_commit_on_conflict.command == ["notify"]


def test_load_source_when_merged(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """複数の YAML を重ねる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    write_files(root, sample_files)
    write_files(tmp_path / "local", {"local.yaml": "description: 後の値\n"})
    entry = make_entry([str(root / "project-index.yaml"), str(tmp_path / "local" / "local.yaml")])
    # 実行
    served, _ = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert served.config.description == "後の値"
    assert served.root == root


def test_load_source_when_disabled(make_entry: Callable[..., SourceEntry]) -> None:
    """端末の設定で無効（正常系）。"""
    # 準備
    entry = make_entry("/tmp/none/project-index.yaml", source_id="a", enabled=False)
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "disabled"


def test_load_source_when_config_missing(make_entry: Callable[..., SourceEntry]) -> None:
    """設定のファイルが無い（正常系）。"""
    # 準備
    entry = make_entry("/tmp/none.yaml", source_id="a")
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [error.path for error in status.errors] == ["config[0]"]


def test_load_source_when_config_broken(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """設定のファイルを YAML として読み込めない（正常系）。"""
    # 準備
    write_files(tmp_path, {"project-index.yaml": "name: [\n"})
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [error.path for error in status.errors] == ["config[0]"]
    assert status.errors[0].rule.startswith("YAML として読み込めない:")


def test_load_source_when_invalid(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """検証に失敗する（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": "name: sample\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"
        },
    )
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    with caplog.at_level(logging.ERROR):
        served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [error.path for error in status.errors] == ["documents[0].paths"]
    assert "sample: documents[0].paths: 必須のキーが無い" in caplog.text


def test_load_source_when_script_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """スクリプトが無い（正常系）。"""
    # 準備
    config = (
        sample_files["project-index.yaml"]
        + "converters:\n  - id: c\n    run: [python3, scripts/none.py]\n"
    )
    write_files(tmp_path, {**sample_files, "project-index.yaml": config})
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [error.path for error in status.errors] == ["converters[0]"]


def test_load_source_when_version_old(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """設定のバージョンが古い（正常系）。"""
    # 準備
    monkeypatch.setattr(service_module, "SOURCE_CONFIG_VERSION", "2")
    write_files(
        tmp_path,
        {
            **sample_files,
            "project-index.yaml": 'version: "1"\n' + sample_files["project-index.yaml"],
        },
    )
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    with caplog.at_level(logging.WARNING):
        served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert status.status == "serving"
    assert status.config_version == ("1", "2")
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_load_source_when_legacy(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """前の形式の設定（正常系）。"""
    # 準備
    legacy = (
        'version: "1"\n'
        "name: sample\n"
        "documents:\n"
        "  - id: rules\n"
        "    type: markdown\n"
        "    paths: [docs/rule/*.yaml]\n"
        "    schema: schemas/rule.schema.yaml\n"
    )
    write_files(tmp_path, {**sample_files, "project-index.yaml": legacy})
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    with caplog.at_level(logging.ERROR):
        served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [error.path for error in status.errors] == ["documents[0].type"]
    assert "project-index migrate --source" in caplog.text
    assert str(tmp_path / "project-index.yaml") in caplog.text


def test_load_source_when_not_git(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """Git の管理外のフォルダ（正常系）。"""
    # 準備
    write_files(tmp_path / "plain", sample_files)
    entry = make_entry(str(tmp_path / "plain" / "project-index.yaml"))
    # 実行
    served, _ = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert served.is_git is False
    assert served.repo_root is None


@pytest.fixture
def cloned_source(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_served_source: Callable[..., ServedSource],
) -> ServedSource:
    """git リポジトリのクローン本体の配信元を返す。"""
    root = git_repo(sample_files)
    return make_served_source(
        id="sample",
        root=root,
        config_files=[root / "project-index.yaml"],
        is_git=True,
        repo_root=root,
    )


@pytest.fixture
def worktree(cloned_source: ServedSource, run_git: Callable[..., str], tmp_path: Path) -> Path:
    """クローン本体のワークツリーを作って返す。"""
    path = tmp_path / "wt"
    run_git(cloned_source.root, "worktree", "add", "-b", "feat/x", str(path))
    return path


def test_load_source_at(
    cloned_source: ServedSource,
    worktree: Path,
    sample_files: dict[str, str],
) -> None:
    """ワークツリーの設定（正常系）。"""
    # 準備
    extra = "  - id: notes\n    paths: [docs/note/*.yaml]\n    schema: schemas/rule.schema.yaml\n"
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行
    result = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert [row.id for row in result.config.documents] == ["rules", "notes"]
    assert result.root == worktree
    assert result.id == "sample"


def test_load_source_at_when_config_missing(cloned_source: ServedSource, worktree: Path) -> None:
    """設定のファイルが無い（異常系）。"""
    # 準備
    (worktree / "project-index.yaml").unlink()
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    assert [v.path for v in exc_info.value.violations] == ["config[0]"]


def test_load_source_at_when_ignored_config(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    sample_files: dict[str, str],
    make_served_source: Callable[..., ServedSource],
    tmp_path: Path,
) -> None:
    """無視した先頭の設定はクローン本体のものを使う（正常系）。"""
    # 準備
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    root = git_repo({**files, ".gitignore": "project-index.local.yaml\n"})
    local = root / "project-index.local.yaml"
    local.write_text(sample_files["project-index.yaml"], encoding="utf-8")
    source = make_served_source(
        id="sample", root=root, config_files=[local], is_git=True, repo_root=root
    )
    path = tmp_path / "wt"
    run_git(root, "worktree", "add", "-b", "feat/x", str(path))
    # 実行
    result = load_source_at(source, path, exclusion_check=search_exclude_violations)
    # 検証
    assert result.config_files[0] == local
    assert result.root == path


def test_load_source_at_when_invalid(cloned_source: ServedSource, worktree: Path) -> None:
    """検証に通らない（異常系）。"""
    # 準備
    (worktree / "project-index.yaml").write_text(
        "name: sample\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n",
        encoding="utf-8",
    )
    # 実行・検証
    with pytest.raises(ValidationFailedError) as exc_info:
        load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    assert [v.path for v in exc_info.value.violations] == ["documents[0].paths"]


def test_load_source_at_when_unchanged(
    cloned_source: ServedSource, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定が変わっていなければ作り直さない（正常系）。"""
    # 準備
    calls: list[Path | None] = []
    original = service_module.assemble_source

    def counting_assemble_source(*args: object, **kwargs: object) -> object:
        calls.append(cast("Path | None", kwargs.get("root_override")))
        return cast("Callable[..., object]", original)(*args, **kwargs)

    monkeypatch.setattr(service_module, "assemble_source", counting_assemble_source)
    # 実行
    first = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    second = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert second is first
    assert calls == [worktree]


def test_load_source_at_when_config_changed(
    cloned_source: ServedSource,
    worktree: Path,
    sample_files: dict[str, str],
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_served_source: Callable[..., ServedSource],
    tmp_path: Path,
) -> None:
    """設定が変われば作り直す（正常系）。"""
    # 準備
    extra = "  - id: notes\n    paths: [docs/note/*.yaml]\n    schema: schemas/rule.schema.yaml\n"
    first = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    (worktree / "project-index.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行（ワークツリーの設定を変えた）
    changed = load_source_at(cloned_source, worktree, exclusion_check=search_exclude_violations)
    # 実行（元の配信元を再読み込みした別のオブジェクト）
    reloaded_base = make_served_source(
        id="sample",
        root=cloned_source.root,
        config_files=[cloned_source.root / "project-index.yaml"],
        is_git=True,
        repo_root=cloned_source.root,
    )
    rebuilt = load_source_at(reloaded_base, worktree, exclusion_check=search_exclude_violations)
    # 準備（無視した先頭の設定がワークツリーに無い配信元）
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    ignored_root = git_repo({**files, ".gitignore": "project-index.local.yaml\n"}, name="ignored")
    local = ignored_root / "project-index.local.yaml"
    local.write_text(sample_files["project-index.yaml"], encoding="utf-8")
    ignored_source = make_served_source(
        id="ignored",
        root=ignored_root,
        config_files=[local],
        is_git=True,
        repo_root=ignored_root,
    )
    ignored_worktree = tmp_path / "ignored-wt"
    run_git(ignored_root, "worktree", "add", "-b", "feat/y", str(ignored_worktree))
    before_local = load_source_at(
        ignored_source, ignored_worktree, exclusion_check=search_exclude_violations
    )
    (ignored_worktree / "project-index.local.yaml").write_text(
        sample_files["project-index.yaml"] + extra, encoding="utf-8"
    )
    # 実行（ワークツリーの同じパスに無視した設定を置いた）
    after_local = load_source_at(
        ignored_source, ignored_worktree, exclusion_check=search_exclude_violations
    )
    # 検証
    assert changed is not first
    assert [row.id for row in changed.config.documents] == ["rules", "notes"]
    assert rebuilt is not changed
    assert [row.id for row in rebuilt.config.documents] == ["rules", "notes"]
    assert before_local.config_files[0] == local
    assert after_local is not before_local
    assert after_local.config_files[0] == ignored_worktree / "project-index.local.yaml"
    assert [row.id for row in after_local.config.documents] == ["rules", "notes"]


def test_assemble_source(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """`root_override` のフォルダを配信元のフォルダにする（正常系）。"""
    # 準備
    root = tmp_path / "root"
    write_files(
        root, {key: value for key, value in sample_files.items() if key != "project-index.yaml"}
    )
    config_dir = tmp_path / "cfg"
    write_files(config_dir, {"project-index.yaml": sample_files["project-index.yaml"]})
    # 実行
    served, config, violations = assemble_source(
        [config_dir / "project-index.yaml"],
        source_id=None,
        scope_read=[],
        scope_write=None,
        root_override=root,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is not None
    assert config is not None
    assert served.root == root
    assert violations == []


def test_assemble_source_when_script_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """スクリプトの確かめの失敗は設定を残す（正常系）。"""
    # 準備
    config_text = (
        sample_files["project-index.yaml"]
        + "converters:\n  - id: conv\n    run: [python3, scripts/none.py]\n"
    )
    write_files(tmp_path, {**sample_files, "project-index.yaml": config_text})
    # 実行
    served, config, violations = assemble_source(
        [tmp_path / "project-index.yaml"],
        source_id=None,
        scope_read=[],
        scope_write=None,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is None
    assert config is not None
    assert len(violations) == 1


def test_source_schema_json() -> None:
    """配布のファイルと一致する（正常系）。"""
    # 準備
    from project_index.features.sources.service import source_schema_json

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
    from project_index.features.sources.service import source_schema_json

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


KIND_A_ROW = "  - id: kind_a\n    paths: [docs/a/*.yaml]\n    schema: schemas/a.schema.yaml\n"


@pytest.fixture
def develop_ahead(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    commit_all: Callable[..., str],
    sample_files: dict[str, str],
) -> tuple[Path, str]:
    """`develop` にだけ `kind_a` の行とスキーマを commit し、`master` を checkout したクローンと `develop` の commit を返す。"""
    root = git_repo(sample_files)
    run_git(root, "branch", "master")
    develop = commit_all(
        root,
        {
            "project-index.yaml": sample_files["project-index.yaml"] + KIND_A_ROW,
            "schemas/a.schema.yaml": RULE_SCHEMA,
        },
    )
    run_git(root, "checkout", "master")
    return root, develop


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


def test_load_source_when_default_ref(
    develop_ahead: tuple[Path, str], make_entry: Callable[..., SourceEntry]
) -> None:
    """default_ref の設定とスキーマで組み立てる（正常系）。"""
    # 準備
    root, develop = develop_ahead
    entry = make_entry(str(root / "project-index.yaml"))
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert status.status == "serving"
    assert served is not None
    assert [table.id for table in served.config.documents] == ["rules", "kind_a"]
    assert "kind_a" in served.schemas
    assert served.config_commit == develop


def test_load_source_when_worktree_config(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """ワークツリーの設定でもメインから数える（正常系）。"""
    # 準備
    files = {
        **sample_files,
        "project-index.yaml": sample_files["project-index.yaml"]
        + "worktrees: [.claude/worktrees/*]\n",
    }
    root = git_repo(files, branch="main")
    worktree = root / ".claude/worktrees/develop"
    run_git(root, "worktree", "add", "-b", "develop", str(worktree))
    entry = make_entry(str(worktree / "project-index.yaml"))
    # 実行
    served, _ = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is not None
    assert served.worktree_globs == [str(root.resolve() / ".claude/worktrees/*")]


def test_load_source_when_converter_cache(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """converters の行の cache を読む（正常系）。"""
    # 準備
    config = (
        sample_files["project-index.yaml"]
        + "converters:\n"
        + "  - id: c1\n    run: [python3, scripts/c.py]\n    cache: false\n"
        + "  - id: c2\n    run: [python3, scripts/c.py]\n"
    )
    write_files(
        tmp_path, {**sample_files, "project-index.yaml": config, "scripts/c.py": "print('# c')\n"}
    )
    entry = make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert status.status == "serving"
    assert served is not None
    assert served.script("converters", "c1").cache is False
    assert served.script("converters", "c2").cache is True


def test_read_default_ref_config(develop_ahead: tuple[Path, str]) -> None:
    """別のブランチを checkout していても default_ref を読む（正常系）。"""
    from project_index.features.sources.service import read_default_ref_config

    # 準備
    root, develop = develop_ahead
    # 実行
    result = read_default_ref_config(root / "project-index.yaml")
    # 検証
    assert result is not None
    assert result[0] == develop
    assert "id: kind_a" in result[1]


def test_read_default_ref_config_when_not_git(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """Git の管理外（正常系）。"""
    from project_index.features.sources.service import read_default_ref_config

    # 準備
    write_files(tmp_path / "plain", sample_files)
    # 実行
    result = read_default_ref_config(tmp_path / "plain" / "project-index.yaml")
    # 検証
    assert result is None


def test_read_default_ref_config_when_ref_missing(
    git_repo: Callable[..., Path], sample_files: dict[str, str]
) -> None:
    """default_ref が無い（異常系）。"""
    from project_index.features.sources.service import read_default_ref_config

    # 準備
    files = {
        **sample_files,
        "project-index.yaml": sample_files["project-index.yaml"] + "default_ref: none\n",
    }
    root = git_repo(files)
    # 実行・検証
    with pytest.raises(ValidationFailedError, match="none を解けません") as exc_info:
        read_default_ref_config(root / "project-index.yaml")
    assert [item.path for item in exc_info.value.violations] == ["default_ref"]


def test_read_default_ref_config_when_ignored(
    git_repo: Callable[..., Path], run_git: Callable[..., str], sample_files: dict[str, str]
) -> None:
    """無視されている先頭の設定はディスクから読む（正常系）。"""
    from project_index.features.sources.service import read_default_ref_config

    # 準備
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    root = git_repo({**files, ".gitignore": "project-index.local.yaml\n"})
    text = sample_files["project-index.yaml"] + "default_ref: develop\n"
    (root / "project-index.local.yaml").write_text(text, encoding="utf-8")
    develop = run_git(root, "rev-parse", "develop").strip()
    # 実行
    result = read_default_ref_config(root / "project-index.local.yaml")
    # 検証
    assert result == (develop, text)


def test_read_default_ref_config_when_not_committed(
    git_repo: Callable[..., Path], sample_files: dict[str, str]
) -> None:
    """無視していない先頭の設定が default_ref に無い（異常系）。"""
    from project_index.features.sources.service import read_default_ref_config

    # 準備
    files = {k: v for k, v in sample_files.items() if k != "project-index.yaml"}
    root = git_repo(files)
    (root / "project-index.yaml").write_text(sample_files["project-index.yaml"], encoding="utf-8")
    # 実行・検証
    with pytest.raises(
        ValidationFailedError, match=r"develop に project-index\.yaml がありません"
    ) as exc_info:
        read_default_ref_config(root / "project-index.yaml")
    assert [item.path for item in exc_info.value.violations] == ["config[0]"]


BRAIN_CONFIG = (
    "name: brain\n"
    "paths_base: ../../..\n"
    "documents:\n"
    "  - id: knowhow\n"
    "    paths: [docs/knowhow/*.yaml, content/node-docs/shared/*.yaml]\n"
    "    schema: note.schema.yaml\n"
)
NOTE_SCHEMA = "title: note\ntype: object\n"


@pytest.fixture
def brain_files() -> dict[str, str]:
    """ノードのフォルダに設定ファイルを置き、上のフォルダの文書を配信するリポジトリのファイルを返す。"""
    return {
        "content/node-docs/brain/project-index.yaml": BRAIN_CONFIG,
        "content/node-docs/brain/note.schema.yaml": NOTE_SCHEMA,
        "content/node-docs/brain/sub/.keep": "",
        "docs/knowhow/a.yaml": "id: a\n",
        "content/node-docs/shared/b.yaml": "id: b\n",
    }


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


def test_load_source_when_paths_base_set(
    git_repo: Callable[..., Path],
    brain_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """paths の基準のフォルダを指定する（正常系）。"""
    # 準備
    repo = git_repo(brain_files)
    entry = make_entry(str(repo / "content/node-docs/brain/project-index.yaml"))
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert status.status == "serving"
    assert served is not None
    assert served.root == repo
    assert served.config_dir == PurePosixPath("content/node-docs/brain")
    assert served.schemas["knowhow"] == {"title": "note", "type": "object"}
    assert served.scope_write == [str(repo / "content/node-docs/brain")]


@pytest.mark.parametrize(
    ("paths_base", "rule"),
    [
        pytest.param(
            "sub", "設定ファイルのフォルダかそれより上のフォルダを指してください: sub", id="below"
        ),
        pytest.param("../../../..", "リポジトリの外を指しています: ../../../..", id="outside_repo"),
    ],
)
def test_load_source_when_paths_base_invalid(
    git_repo: Callable[..., Path],
    brain_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    paths_base: str,
    rule: str,
) -> None:
    """paths の基準のフォルダが範囲の外（正常系）。"""
    # 準備
    files = dict(brain_files)
    files["content/node-docs/brain/project-index.yaml"] = BRAIN_CONFIG.replace(
        "paths_base: ../../..", f"paths_base: {paths_base}"
    )
    repo = git_repo(files)
    entry = make_entry(str(repo / "content/node-docs/brain/project-index.yaml"))
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [(v.path, v.rule) for v in status.errors] == [("paths_base", rule)]


def test_load_source_at_when_paths_base_set(
    git_repo: Callable[..., Path],
    brain_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    run_git: Callable[..., str],
    tmp_path: Path,
) -> None:
    """ワークツリーでも基準のフォルダを解く（正常系）。"""
    # 準備
    repo = git_repo(brain_files)
    served, _ = load_source(
        make_entry(str(repo / "content/node-docs/brain/project-index.yaml")),
        index=0,
        exclusion_check=search_exclude_violations,
    )
    assert served is not None
    worktree = tmp_path / "wt"
    run_git(repo, "worktree", "add", "-b", "feat/x", str(worktree))
    # 実行
    result = load_source_at(served, worktree, exclusion_check=search_exclude_violations)
    # 検証
    assert result.root == worktree
    assert result.config_dir == PurePosixPath("content/node-docs/brain")


def test_resolve_paths_base(tmp_path: Path) -> None:
    """上のフォルダを基準にする（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    config_root = repo / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    result = service_module._resolve_paths_base("../..", config_root, repo)
    # 検証
    assert result == (repo, [])


def test_resolve_paths_base_when_unset(tmp_path: Path) -> None:
    """省いた設定（正常系）。"""
    # 準備
    config_root = tmp_path / "a"
    config_root.mkdir()
    # 実行
    result = service_module._resolve_paths_base(None, config_root, None)
    # 検証
    assert result == (config_root, [])


def test_resolve_paths_base_when_below(tmp_path: Path) -> None:
    """設定ファイルのフォルダの下（正常系）。"""
    # 準備
    repo = tmp_path / "repo"
    config_root = repo / "a" / "b"
    (config_root / "sub").mkdir(parents=True)
    # 実行
    base, violations = service_module._resolve_paths_base("sub", config_root, repo)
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
    base, violations = service_module._resolve_paths_base("../../..", config_root, repo)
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
    result = service_module._resolve_paths_base("../..", config_root, None)
    # 検証
    assert result == (tmp_path / "x", [])


def test_resolve_paths_base_when_missing(tmp_path: Path) -> None:
    """無いフォルダ（正常系）。"""
    # 準備
    config_root = tmp_path / "a" / "b"
    config_root.mkdir(parents=True)
    # 実行
    _, violations = service_module._resolve_paths_base("../none", config_root, None)
    # 検証
    assert "フォルダがありません: ../none" in [v.rule for v in violations]


@pytest.fixture
def local_repo(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> Path:
    """配信元のファイルを commit せずに置いた git リポジトリを返す。"""
    root = git_repo({"README.md": "readme\n"})
    write_files(
        root,
        {
            "project-index.local.yaml": sample_files["project-index.yaml"],
            "schemas/rule.schema.yaml": sample_files["schemas/rule.schema.yaml"],
            "docs/rule/doc-1.yaml": sample_files["docs/rule/doc-1.yaml"],
        },
    )
    return root


def test_assemble_source_when_disk_storage(local_repo: Path) -> None:
    """disk は Git の作業ツリーの中でも Git を参照しない（正常系）。"""
    # 準備
    config_file = local_repo / "project-index.local.yaml"
    # 実行
    served, _, violations = assemble_source(
        [config_file],
        source_id=None,
        scope_read=[],
        scope_write=None,
        storage="disk",
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert violations == []
    assert served is not None
    assert served.is_git is False
    assert served.repo_root is None
    assert served.main_root is None
    assert served.worktree_globs == []
    assert served.storage == "disk"


def test_assemble_source_when_git_storage_outside_work_tree(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """Git の作業ツリーの外に git を指定する（正常系）。"""
    # 準備
    write_files(tmp_path / "plain", sample_files)
    # 実行
    served, config, violations = assemble_source(
        [tmp_path / "plain" / "project-index.yaml"],
        source_id=None,
        scope_read=[],
        scope_write=None,
        storage="git",
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is None
    assert config is None
    assert [violation.path for violation in violations] == ["storage.type"]


def test_load_source_when_disk_storage(
    local_repo: Path, make_entry: Callable[..., SourceEntry]
) -> None:
    """disk の行は default_ref を読まずに配信する（正常系）。"""
    # 準備
    entry = make_entry(str(local_repo / "project-index.local.yaml"), storage={"type": "disk"})
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert status.status == "serving"
    assert served is not None
    assert served.storage == "disk"
    assert served.config_commit is None


def test_load_source_when_git_storage_outside_work_tree(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """Git の作業ツリーの外に git を指定した行を配信しない（正常系）。"""
    # 準備
    write_files(tmp_path / "plain", sample_files)
    entry = make_entry(str(tmp_path / "plain" / "project-index.yaml"), storage={"type": "git"})
    # 実行
    served, status = load_source(entry, index=1, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert status.status == "not_served"
    assert [violation.path for violation in status.errors] == ["sources[1].storage.type"]


def test_load_source_when_unit(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """文書の行ごとのスキーマの確かめと読み込みを 1 件ずつ包む（正常系）。"""
    # 準備
    config = (
        "name: units\n"
        "documents:\n"
        "  - id: a\n    paths: [a/*.yaml]\n    schema: schemas/a.schema.yaml\n"
        "  - id: b\n    paths: [b/*.yaml]\n    schema: schemas/b.schema.yaml\n"
        "  - id: c\n    paths: [c/*.yaml]\n    schema: schemas/c.schema.yaml\n"
    )
    root = tmp_path / "units"
    write_files(
        root,
        {
            "project-index.yaml": config,
            "schemas/a.schema.yaml": "title: a\ntype: object\n",
            "schemas/b.schema.yaml": "title: b\ntype: object\n",
            "schemas/c.schema.yaml": "title: c\ntype: object\n",
        },
    )
    entry = make_entry(str(root / "project-index.yaml"))
    entered: list[str] = []

    @contextlib.contextmanager
    def unit() -> Generator[None]:
        entered.append("unit")
        yield

    plain, _ = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 実行
    served, status = load_source(
        entry, index=0, unit=unit, exclusion_check=search_exclude_violations
    )
    # 検証
    assert status.status == "serving"
    assert served is not None
    assert plain is not None
    assert entered == ["unit"] * 6
    assert served.schemas == plain.schemas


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


def test_assemble_values(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """値から配信元を組み立てる（正常系）。"""
    # 準備
    write_files(tmp_path, sample_files)
    # 実行
    served, config, violations = assemble_values(
        _config_value(),
        root=tmp_path,
        source_id="builtin",
        scope_read=[],
        scope_write=[],
        outside_read=True,
        storage="disk",
        builtin=True,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert violations == []
    assert config is not None
    assert served is not None
    assert served.scope_write == []
    assert served.builtin is True


def test_assemble_values_when_metadata_only_kinds(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """本文の直コミットを断る種類を読む（正常系）。"""
    # 準備
    write_files(tmp_path, sample_files)
    rows: YamlValue = [
        {"id": kind, "paths": [f"docs/{kind}/*.yaml"], "schema": "schemas/rule.schema.yaml"}
        for kind in ("note", "files", "memo")
    ]
    value = _config_value(
        documents=rows,
        direct_commit={
            "branch": "develop",
            "kinds": ["note", {"id": "files", "body": False}, {"id": "memo"}],
        },
    )
    # 実行
    _served, config, violations = assemble_values(
        value,
        root=tmp_path,
        source_id=None,
        scope_read=[],
        scope_write=[],
        outside_read=True,
        storage="disk",
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert violations == []
    assert config is not None
    assert config.direct_commit is not None
    assert config.direct_commit.kinds == ["note", "files", "memo"]
    assert config.direct_commit.metadata_only_kinds == ["files"]


def test_assemble_values_when_invalid(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """検証に通らない値（異常系）。"""
    # 準備
    write_files(tmp_path, sample_files)
    value = _config_value(
        documents=[{"id": "rules", "schema": "schemas/rule.schema.yaml"}],
    )
    # 実行
    served, _config, violations = assemble_values(
        value,
        root=tmp_path,
        source_id=None,
        scope_read=[],
        scope_write=[],
        outside_read=True,
        storage="disk",
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is None
    assert "documents[0].paths" in [violation.path for violation in violations]


def test_direct_commit_checks(make_source_config: Callable[..., SourceConfig]) -> None:
    """違反と警告を分ける（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note", "meme"]),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"master"}, terminal_kinds=["rule"]
    )
    # 検証
    assert [item.path for item in violations] == ["direct_commit.kinds[1]"]
    assert [item.path for item in warnings] == [
        "direct_commit.branch",
        "sources[].direct_commit.kinds.rule",
    ]


def test_direct_commit_checks_when_absent(make_source_config: Callable[..., SourceConfig]) -> None:
    """設定が無い（正常系）。"""
    # 準備
    config = make_source_config(direct_commit=None)
    # 実行
    result = direct_commit_checks(config, worktree_branches=set(), terminal_kinds=["rule"])
    # 検証
    assert result == ([], [])


def test_direct_commit_checks_when_write_api_kinds(
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """書き込みの API の種類も配信元の種類と照らす（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note"]),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"develop"}, terminal_write_api_kinds=["note", "rule"]
    )
    # 検証
    assert violations == []
    assert [item.path for item in warnings] == ["sources[].direct_commit.write_api_kinds[1]"]


def test_direct_commit_checks_when_write_api_config(
    make_source_config: Callable[..., SourceConfig],
) -> None:
    """配信元の設定で許可していない配信元の端末の許可を警告する（正常系）。"""
    # 準備
    config = make_source_config(
        documents=[
            DocumentTable(id="note", paths=["docs/note/*.yaml"], schema_path="schemas/note.yaml")
        ],
        direct_commit=DirectCommitConfig(branch="develop", kinds=["note"], config=False),
    )
    # 実行
    violations, warnings = direct_commit_checks(
        config, worktree_branches={"develop"}, terminal_write_api_config=True
    )
    # 検証
    assert violations == []
    assert [item.path for item in warnings] == ["sources[].direct_commit.write_api_config"]


def test_assemble_values_when_config_only(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
) -> None:
    """配信元の設定だけを許可する直コミット（正常系）。"""
    # 準備
    write_files(tmp_path, sample_files)
    value = _config_value(direct_commit={"branch": "develop", "config": True})
    # 実行
    _served, config, violations = assemble_values(
        value,
        root=tmp_path,
        source_id=None,
        scope_read=[],
        scope_write=[],
        outside_read=True,
        storage="disk",
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert violations == []
    assert config is not None
    assert config.direct_commit is not None
    assert config.direct_commit.config is True
    assert config.direct_commit.kinds == []


def test_source_worktree_branches(
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_served_source: Callable[..., ServedSource],
) -> None:
    """worktrees に該当するワークツリーだけ（正常系）。"""
    # 準備
    root = git_repo({"project-index.yaml": "name: sample\n"}, branch="master")
    run_git(
        root, "worktree", "add", "-b", "develop", str(root / ".claude" / "worktrees" / "develop")
    )
    source = make_served_source(
        root=root,
        is_git=True,
        repo_root=root,
        worktree_globs=[str(root / ".claude" / "worktrees" / "*")],
    )
    # 実行
    result = source_worktree_branches(source)
    # 検証
    assert result == {"develop"}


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
