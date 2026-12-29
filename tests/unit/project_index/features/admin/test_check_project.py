from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.admin.check_project import check_project
from project_index.features.admin.types import CheckProjectRequest
from tests.unit.project_index.conftest import SAMPLE_CONFIG, SAMPLE_SCHEMA, git_timeout
from tests.unit.project_index.features.admin.conftest import (
    RULE_SCHEMA,
    admin_handlers,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from project_index.features.settings.types import (
        SourceEntry,
        TerminalConfig,
    )


BROKEN_CONFIG = "name: {name}\ndocuments:\n  - id: rules\n    schema: schemas/rule.schema.yaml\n"


EMPTY_NOTES_CONFIG = (
    "name: empty\n"
    "documents:\n"
    "  - id: notes\n"
    "    paths: [notes/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
)


SCRIPT_MISSING_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "converters:\n"
    "  - id: conv\n"
    "    run: [python3, scripts/missing.py]\n"
)


FILES_ROW_CONFIG = (
    "name: files\n"
    "documents:\n"
    "  - id: docs\n"
    "    paths: [files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


FILES_SCHEMA_TEMPLATE = Path(__file__).parents[5] / "templates" / "files.schema.yaml"


def test_check_project(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """違反が無い配信元の同期の件数と内訳を返す（正常系）。"""
    # 準備
    config = make_source_dir("alpha", unindexed=1)
    handlers = admin_handlers(make_terminal_config, make_entry(str(config), source_id="reg"))
    request = CheckProjectRequest(path=str(config.parent))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert result.registered_id == "reg"
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.unindexed_files == 1
    assert len(result.sync.items) == 1


def test_check_project_when_common_key_mismatch(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """型に合わない共通のキーを同期のずれに数え、違反にしない（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": SAMPLE_CONFIG,
            "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
            "docs/rule/doc-1.yaml": 'id: doc-1\nname: 文書 1\nport: "8080"\n',
        },
    )
    handlers = admin_handlers(
        make_terminal_config, make_entry(str(tmp_path / "project-index.yaml"), source_id="sample")
    )
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.mismatched_common_keys == 1
    assert [(item.kind, item.path) for item in result.sync.items] == [
        ("mismatched_common_keys", "rules: doc-1: port（str）")
    ]


def test_check_project_when_violations(
    tmp_path: Path, make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """違反があれば違反だけを返す（正常系）。"""
    # 準備
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(tmp_path), config=BROKEN_CONFIG.format(name="broken"))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert len(result.violations) >= 1
    assert result.sync is None
    assert result.missing_paths == []
    assert result.script_errors == []


def test_check_project_when_script_missing(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """動かないスクリプトを script_errors に入れる（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": SCRIPT_MISSING_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.script for item in result.script_errors] == ["python3 scripts/missing.py"]
    assert result.sync is None


DIRECT_COMMIT_CONFIG = (
    "name: direct\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/note/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "direct_commit:\n"
    "  branch: develop\n"
    "  kinds: [note, meme]\n"
)


def test_check_project_when_direct_commit(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """直コミットの設定の違反と警告（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": DIRECT_COMMIT_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/note/n1.yaml": "id: n1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.path for item in result.violations] == ["direct_commit.kinds[1]"]
    assert "direct_commit.branch" in [item.path for item in result.warnings]


DIRECT_COMMIT_OBJECT_CONFIG = (
    "name: direct\n"
    "documents:\n"
    "  - id: note\n"
    "    paths: [docs/note/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "  - id: files\n"
    "    paths: [docs/files/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "direct_commit:\n"
    "  branch: develop\n"
)


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        pytest.param(
            '  kinds: [note, {id: files, body: "false"}]\n',
            ("direct_commit.kinds[1].body", "boolean"),
            id="body_not_boolean",
        ),
        pytest.param(
            "  kinds: [note, {id: memo, body: false}]\n",
            ("direct_commit.kinds[1]", "memo"),
            id="id_not_in_documents",
        ),
    ],
)
def test_check_project_when_direct_commit_object_kinds(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    kinds: str,
    expected: tuple[str, str],
) -> None:
    """直コミットの設定のオブジェクトの要素の違反（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": DIRECT_COMMIT_OBJECT_CONFIG + kinds,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/note/n1.yaml": "id: n1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.path for item in result.violations] == [expected[0]]
    assert expected[1] in result.violations[0].rule


def test_check_project_when_missing_paths(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """当たるファイルが無い範囲を返す（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {"project-index.yaml": EMPTY_NOTES_CONFIG, "schemas/rule.schema.yaml": RULE_SCHEMA},
    )
    (tmp_path / "notes").mkdir()
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.missing_paths == ["notes/*.yaml"]


def test_check_project_when_items_over_limit(
    make_source_dir: Callable[..., Path], make_terminal_config: Callable[..., TerminalConfig]
) -> None:
    """内訳を上限で切り、件数は全件を数える（正常系）。"""
    # 準備
    config = make_source_dir("alpha", unindexed=51)
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(config.parent)), handlers=handlers)
    # 検証
    assert result.sync is not None
    assert result.sync.unindexed_files == 51
    assert len(result.sync.items) == 50


def test_check_project_when_records_schema_mismatch(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """records の行のスキーマが 1 行のスキーマを持たなければ違反にする（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": FILES_ROW_CONFIG,
            "schemas/files.schema.yaml": (
                "title: file\n"
                "type: object\n"
                "required: [files]\n"
                "properties:\n"
                "  files:\n"
                "    type: array\n"
            ),
            "files.yaml": "files:\n  - path: a.md\n",
            "a.md": "# a\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [violation.path for violation in result.violations] == ["documents[0].schema"]
    assert "properties.files.items" in result.violations[0].rule
    assert result.sync is None


def test_check_project_when_records_schema(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """setup が作る組み合わせは違反にしない（正常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": FILES_ROW_CONFIG,
            "schemas/files.schema.yaml": FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"),
            "files.yaml": "files:\n  - path: a.md\n",
            "a.md": "# a\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert result.violations == []


def test_check_project_when_alias_and_nav(
    make_alias_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """エイリアスのキーの違反と nav の警告（正常系）。"""
    # 準備
    config = make_alias_source_dir(broken=True, none_nav=True)
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(config.parent)), handlers=handlers)
    # 検証
    assert [(item.doc, item.path) for item in result.violations] == [
        ("docs/term/broken.yaml", "aliases")
    ]
    assert len(result.warnings) == 1
    assert result.warnings[0].path.startswith("nav.tabs[1].")
    assert result.warnings[0].rule.startswith("none:")
    assert result.alias_schema_version == "v0.3.0"


def test_check_project_when_paths_base_invalid(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """paths_base と paths の範囲の違反（正常系）。"""
    # 準備
    write_files(
        tmp_path / "brain",
        {
            "project-index.yaml": (
                "name: brain\n"
                "paths_base: sub\n"
                "documents:\n"
                "  - id: notes\n"
                "    paths: [docs/a/*.yaml, docs/b/*.yaml, ../outside/*.yaml]\n"
                "    schema: note.schema.yaml\n"
            ),
            "note.schema.yaml": "title: note\ntype: object\n",
            "sub/.keep": "",
        },
    )
    handlers = admin_handlers(make_terminal_config)
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path / "brain")), handlers=handlers)
    # 検証
    assert sorted(violation.path for violation in result.violations) == [
        "documents[0].paths[2]",
        "paths_base",
    ]
    assert result.sync is None


def test_check_project_when_disk_storage(
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """disk を指定して commit していない設定を検査する（正常系）。"""
    # 準備
    root = git_repo({"README.md": "readme\n"})
    write_files(
        root,
        {
            "project-index.local.yaml": sample_files["project-index.yaml"],
            "schemas/rule.schema.yaml": sample_files["schemas/rule.schema.yaml"],
            "docs/rule/doc-1.yaml": sample_files["docs/rule/doc-1.yaml"],
        },
    )
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(root / "project-index.local.yaml"), storage_type="disk")
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert result.violations == []
    assert result.sync is not None
    assert result.sync.missing_refs == 0
    assert result.sync.unindexed_files == 0
    assert result.sync.missing_body_files == 0


SQLITE_CHECK_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "  - id: notes_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      limit: 1\n"
    "      columns: [{name: id, description: ID}, {name: title, description: タイトル}]\n"
    "  - id: no_table\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: memos\n"
    "      columns: [{name: id, description: ID}]\n"
    "  - id: no_column\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}, {name: heading, description: 見出し}]\n"
    "  - id: no_file\n"
    "    sqlite:\n"
    "      file: data/missing.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
)


def test_check_project_when_sqlite(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    make_notes_db: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
) -> None:
    """SQLite の行のファイル・表・列の欠けを違反にし、上限の超過を警告にする（異常系）。"""
    # 準備
    clone = git_repo(
        {
            "project-index.yaml": SQLITE_CHECK_CONFIG,
            "schemas/rule.schema.yaml": "title: rule\ntype: object\n",
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
            ".gitignore": "data/\n",
        }
    )
    worktree = tmp_path / "wt"
    run_git(clone, "worktree", "add", "-b", "feat", str(worktree))
    make_notes_db(clone)
    handlers = admin_handlers(make_terminal_config)
    request = CheckProjectRequest(path=str(worktree))
    # 実行
    result = check_project(request, handlers=handlers)
    # 検証
    assert [v.path for v in result.violations] == [
        "documents[2].sqlite.table",
        "documents[3].sqlite.columns[1].name",
        "documents[4].sqlite.file",
    ]
    assert [w.path for w in result.warnings] == ["documents[1].sqlite.limit"]
    assert "1" in result.warnings[0].rule


def test_check_project_when_temporary(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの一覧の時間切れを、直コミットの設定の違反にしない（異常系）。"""
    # 準備
    write_files(
        tmp_path,
        {
            "project-index.yaml": DIRECT_COMMIT_CONFIG,
            "schemas/rule.schema.yaml": RULE_SCHEMA,
            "docs/note/n1.yaml": "id: n1\n",
        },
    )
    handlers = admin_handlers(make_terminal_config)

    def timed_out(_source: object) -> object:
        error = git_timeout("worktree", "list")
        raise error

    monkeypatch.setattr(
        "project_index.features.admin.check_project.source_worktree_branches", timed_out
    )
    # 実行
    result = check_project(CheckProjectRequest(path=str(tmp_path)), handlers=handlers)
    # 検証
    assert [item.path for item in result.violations] == ["config[0]"]
    assert result.violations[0].rule.endswith("。もう一度検査してください")
