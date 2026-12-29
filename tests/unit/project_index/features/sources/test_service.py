from __future__ import annotations

import contextlib
import logging
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.types import SourceDirectCommit
from project_index.features.sources import service as service_module
from project_index.features.sources.service import (
    entry_source_id,
    load_source,
)
from tests.unit.project_index.features.sources.conftest import BRAIN_CONFIG

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from project_index.features.settings.types import SourceEntry
    from tests.unit.project_index.conftest import TimeOutGit


RULE_SCHEMA = "title: rule\ntype: object\n"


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


SCRIPT_CONFIG = (
    "worktrees: [.claude/worktrees/*]\n"
    "validators:\n"
    "  - id: check\n"
    "    run: [python3, scripts/check.py]\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [rules]\n"
)


@pytest.mark.parametrize(
    "part",
    [
        pytest.param("--show-toplevel", id="repo_root"),
        pytest.param("--verify", id="default_ref"),
        pytest.param(":project-index.yaml", id="config_file"),
        pytest.param("ls-tree", id="script"),
        pytest.param("--git-common-dir", id="main_repo_root"),
        pytest.param("worktree", id="worktrees"),
    ],
)
def test_load_source_when_temporary(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    time_out_git: TimeOutGit,
    part: str,
) -> None:
    """配信元に及ぶ時間切れを、再試行の対象の `not_served` にする（異常系）。"""
    # 準備
    root = git_repo(
        {
            **sample_files,
            "project-index.yaml": sample_files["project-index.yaml"] + SCRIPT_CONFIG,
            "scripts/check.py": "print('[]')\n",
        }
    )
    entry = make_entry(str(root / "project-index.yaml"))
    calls = time_out_git(lambda args, _cwd: part in " ".join(args))
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert len(calls) == 1
    assert served is None
    assert (status.id, status.status) == ("sample", "not_served")
    assert [violation.path for violation in status.errors] == ["sources[0]"]
    assert status.errors[0].rule.endswith("。自動で再試行します")
    assert status.retry_reason is not None
    assert status.retry_reason.startswith("sources[0]: ")


def test_load_source_when_git_storage_temporary(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    time_out_git: TimeOutGit,
) -> None:
    """`storage.type: git` の行の時間切れを、作業ツリーの外にある違反にしない（異常系）。"""
    # 準備
    root = git_repo(sample_files)
    entry = make_entry(str(root / "project-index.yaml"), storage={"type": "git"})
    time_out_git(lambda args, _cwd: "--show-toplevel" in args)
    # 実行
    served, status = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    # 検証
    assert served is None
    assert [violation.path for violation in status.errors] == ["sources[0]"]


SHARED_ROWS = (
    "  - id: specs\n"
    "    paths: [docs/spec/*.yaml]\n"
    "    schema: {source: shared, path: schemas/spec.schema.yaml, ref: v1}\n"
    "  - id: notes\n"
    "    paths: [docs/note/*.yaml]\n"
    "    schema: {source: shared, path: schemas/note.schema.yaml, ref: v1}\n"
)


def test_load_source_when_schema_temporary(
    git_repo: Callable[..., Path],
    sample_files: dict[str, str],
    make_entry: Callable[..., SourceEntry],
    time_out_git: TimeOutGit,
) -> None:
    """スキーマの参照のみの時間切れは、行を除外して配信する（正常系）。"""
    # 準備
    shared = git_repo({"project-index.yaml": "name: shared\ndocuments: []\n"}, name="shared")
    root = git_repo(
        {**sample_files, "project-index.yaml": sample_files["project-index.yaml"] + SHARED_ROWS}
    )
    entry = make_entry(str(root / "project-index.yaml"))
    calls = time_out_git(lambda _args, cwd: cwd == shared)
    # 実行
    served, status = load_source(
        entry,
        index=0,
        lookup={"shared": shared / "project-index.yaml"}.get,
        exclusion_check=search_exclude_violations,
    )
    # 検証
    assert served is not None
    assert status.status == "serving"
    assert [row.kind for row in status.excluded_rows] == ["specs", "notes"]
    assert status.retry_reason is not None
    assert status.retry_reason.startswith("documents[1].schema: ")
    assert len(calls) == 1
