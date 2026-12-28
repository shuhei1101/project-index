from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources import assemble as assemble_module
from project_index.features.sources.assemble import (
    assemble_source,
    assemble_values,
    compare_config_version,
)
from project_index.integrations.git import GitError
from project_index.shared.errors import ValidationFailedError
from tests.unit.project_index.conftest import git_timeout

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.features.sources.schema_ref import SchemaRef
    from project_index.shared.json_types import YamlObject, YamlValue
    from tests.unit.project_index.conftest import TimeOutGit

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


def test_compare_config_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """同じ・古い・新しい（正常系）。"""
    # 準備
    monkeypatch.setattr(assemble_module, "SOURCE_CONFIG_VERSION", "2")
    # 実行
    same = compare_config_version("2")
    older = compare_config_version("1")
    newer = compare_config_version("3")
    # 検証
    assert (same, older, newer) == ("same", "older", "newer")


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


def test_read_default_ref_config(develop_ahead: tuple[Path, str]) -> None:
    """別のブランチを checkout していても default_ref を読む（正常系）。"""
    from project_index.features.sources.assemble import read_default_ref_config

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
    from project_index.features.sources.assemble import read_default_ref_config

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
    from project_index.features.sources.assemble import read_default_ref_config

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
    from project_index.features.sources.assemble import read_default_ref_config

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
    from project_index.features.sources.assemble import read_default_ref_config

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


@pytest.mark.parametrize(
    "part",
    [
        pytest.param("--show-toplevel", id="repo_root"),
        pytest.param("--verify", id="ref"),
        pytest.param(":project-index.yaml", id="file"),
        pytest.param("check-ignore", id="ignored"),
    ],
)
def test_read_default_ref_config_when_temporary(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    time_out_git: TimeOutGit,
    part: str,
) -> None:
    """時間切れを Git の管理外・無いリビジョン・無いファイルにしない（異常系）。"""
    from project_index.features.sources.assemble import read_default_ref_config

    # 準備
    root = git_repo({"a.yaml": "a: 1\n"})
    write_files(root, {"project-index.yaml": "name: sample\n"})
    calls = time_out_git(lambda args, _cwd: part in " ".join(args))
    # 実行・検証
    with pytest.raises(GitError, match=r"timeouts\.git_sec を超えた"):
        read_default_ref_config(root / "project-index.yaml")
    assert len(calls) == 1


def test_assemble_source_when_temporary(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配信元に及ぶ一時的な失敗を違反 1 件にする（異常系）。"""
    # 準備
    root = git_repo(sample_files)

    def timed_out(_path: object) -> object:
        error = git_timeout("rev-parse", "--git-common-dir")
        raise error

    monkeypatch.setattr(assemble_module, "main_repo_root", timed_out)
    # 実行
    served, config, violations = assemble_source(
        [root / "project-index.yaml"],
        source_id=None,
        scope_read=[],
        scope_write=None,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is None
    assert config is None
    assert [item.path for item in violations] == ["config[0]"]
    assert violations[0].rule.endswith("。もう一度検査してください")


SHARED_ROW = (
    "  - id: specs\n"
    "    paths: [docs/spec/*.yaml]\n"
    "    schema: {source: shared, path: schemas/spec.schema.yaml, ref: v1}\n"
)


def test_assemble_source_when_schema_temporary(
    tmp_path: Path,
    sample_files: dict[str, str],
    write_files: Callable[[Path, dict[str, str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """スキーマの参照の一時的な失敗は、行を除外して組み立てる（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            **sample_files,
            "project-index.yaml": sample_files["project-index.yaml"] + SHARED_ROW,
        },
    )

    def timed_out(ref: SchemaRef, **_kwargs: object) -> object:
        error = git_timeout("rev-parse", ref.ref)
        raise error

    monkeypatch.setattr("project_index.features.sources.config_check.read_schema_ref", timed_out)
    # 実行
    served, _, violations = assemble_source(
        [tmp_path / "project-index.yaml"],
        source_id=None,
        scope_read=[],
        scope_write=None,
        lookup=lambda _source_id: None,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert violations == []
    assert served is not None
    assert [(row.index, row.kind) for row in served.excluded_rows] == [(1, "specs")]
    assert served.retry_reason is not None
    assert served.retry_reason.startswith("documents[1].schema: ")
