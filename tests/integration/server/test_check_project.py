from typing import TYPE_CHECKING

import pytest

from project_index.shared.narrowing import as_yaml_list
from tests.conftest import contents, dig, objects
from tests.integration.server.conftest import (
    DIRECT_RULE_SCHEMA,
    NO_RETRY_SEC,
    NOTE_LIST_SCRIPT,
    NOTE_SCHEMA,
    direct_commit_config,
    shared_ref_files,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.integration.server.conftest import ServerEnv, SourceSpec, TimeOutGit

# どの文書にも当たらない `auto` の条件のタブ `none` を持つ nav
NONE_NAV = (
    "nav:\n"
    "  tabs:\n"
    "    - title: none\n"
    "      items:\n"
    "        - auto: {filter: {field: tags, op: eq, values: [none]}}\n"
)
# `folder_depth` の値が違う `auto` を並べ、最後に入れ子の `auto` を持つ `group` を配置した nav
FOLDER_DEPTH_NAV = (
    "nav:\n"
    "  tabs:\n"
    "    - title: 文書\n"
    "      items:\n"
    "        - auto: {document: sample, group_by: '@folder', folder_depth: 0}\n"
    "        - auto: {document: sample, group_by: '@folder', folder_depth: 1.5}\n"
    "        - auto: {document: sample, group_by: '@folder', folder_depth: \"2\"}\n"
    "        - auto: {document: sample, group_by: '@folder', folder_depth: true}\n"
    "        - auto: {document: sample, group_by: '@folder', folder_depth: 1}\n"
    "        - group: 入れ子\n"
    "          items:\n"
    "            - auto: {document: sample, group_by: '@folder', folder_depth: -1}\n"
)
ALIAS_SCHEMA_VERSION = "v0.3.0"
# 直下の管理用の YAML を読む行 `files` と、その配下の `content/prompts/` を読む行 `prompts`
PROMPT_ROWS = (
    "  - id: files\n"
    "    paths: [files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
    "  - id: prompts\n"
    "    paths: [content/prompts/**/*.yaml]\n"
    "    schema: schemas/prompt.schema.yaml\n"
)

# 行 `rules`（`docs/`）と行 `notes`（`notes/`）を、この順に持つ配信元の設定
IDS_OVERLAP_CONFIG = (
    'version: "3"\n'
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "  - id: notes\n"
    "    paths: [notes/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
)

# 行 `rules`（`docs/`）だけを持つ配信元の設定
RULES_CONFIG = (
    'version: "3"\n'
    "name: sample\n"
    "default_ref: develop\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
)


# 行 `src`（管理用の YAML）・行 `yaml`（src の YAML）・無効の行 `off` が、`src/` の同じファイルを指す
SHARED_FILE_ROWS = (
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
    "  - id: yaml\n"
    "    paths: [src/*.yaml]\n"
    "    schema: schemas/loose.schema.yaml\n"
    "  - id: off\n"
    "    paths: [src/b.py]\n"
    "    schema: schemas/loose.schema.yaml\n"
    "    enabled: false\n"
)


def _listing(folder: Path) -> dict[str, str]:
    """フォルダの下のファイルのパスと中身を集める。"""
    return {
        str(path.relative_to(folder)): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and ".git" not in path.parts
    }


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
) -> None:
    """検証に通る配信元の違反 0 件と同期の件数を返す（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_file_set(1), git=False)
    env = make_server(sample)
    before = _listing(sample.folder)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert "missing_paths" not in result.data
    assert "script_errors" not in result.data
    assert result.data["version_state"] == "current"
    assert dig(result.data, "sync", "unindexed_files") == 1
    assert [dig(item, "path") for item in as_yaml_list(dig(result.data, "sync", "items"))] == [
        "src: src/extra0.py"
    ]
    assert _listing(sample.folder) == before


def test_normal_when_files_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
) -> None:
    """除外の条件に当たるファイルを索引に無いファイルとして数えない（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    files.update(
        {
            "src/files.yaml": "files: []\n",
            "src/a.py": "a = 1\n",
            "src/b.py": "b = 2\n",
            "src/pkg/__init__.py": "",
            "src/uv.lock": "version = 1\n",
        }
    )
    sample = make_source("sample", files, git=False)
    (sample.folder / "src" / "logo.png").write_bytes(b"\x00PNG\r\n")
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert dig(result.data, "sync", "unindexed_files") == 3
    assert [dig(item, "path") for item in as_yaml_list(dig(result.data, "sync", "items"))] == [
        "src: src/a.py",
        "src: src/b.py",
        "src: src/uv.lock",
    ]


def test_normal_when_file_belongs_to_other_row(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """管理用の YAML のフォルダの配下でも、ほかの行の文書になるファイルを数えない（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    files.update(
        {
            "project-index.yaml": sample_config_text(PROMPT_ROWS, version="3"),
            "schemas/prompt.schema.yaml": "title: プロンプト\ntype: object\n",
            # 配信元の直下の管理用の YAML は、ほかの行の文書でない設定・スキーマ・コードを記載する
            "files.yaml": (
                "files:\n"
                "  - path: project-index.yaml\n"
                "  - path: schemas/files.schema.yaml\n"
                "  - path: schemas/prompt.schema.yaml\n"
                "  - path: schemas/sample.schema.yaml\n"
                "  - path: src/a.py\n"
            ),
            "content/prompts/p.yaml": "id: p\nname: プロンプト\n",
        }
    )
    del files["src/files.yaml"]
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "unindexed_files") == 0
    assert "items" not in contents(dig(result.data, "sync"))


def test_normal_when_rows_share_file(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """2 つ以上の有効な documents の行が文書にする同じファイルを、同期の件数と内訳で返却する（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    files.update(
        {
            "project-index.yaml": sample_config_text(SHARED_FILE_ROWS, version="3"),
            "schemas/loose.schema.yaml": "title: 緩いスキーマ\ntype: object\n",
            "src/files.yaml": "files:\n  - path: a.yaml\n  - path: b.py\n",
            # 行 `src` と行 `yaml` の文書の ID も重なる
            "src/a.yaml": "id: src/a.yaml\nname: A\n",
            "src/b.py": "b = 1\n",
        }
    )
    del files["src/a.py"]
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "duplicate_files") == 1
    items = [
        item
        for item in as_yaml_list(dig(result.data, "sync", "items"))
        if dig(item, "kind") == "duplicate_files"
    ]
    assert [dig(item, "path") for item in items] == ["src/a.yaml: src・yaml"]
    # `src/a.yaml` の 2 つの文書の ID の重なりは、同じファイルの重なりのため数えない
    assert dig(result.data, "sync", "duplicate_ids") == 0


def test_normal_when_ids_overlap(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """ID が先の文書と重なり配信から除外した文書を、同期の件数と内訳で返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": IDS_OVERLAP_CONFIG,
            "docs/a.yaml": "id: a\nname: A\n",
            "docs/b.yaml": "id: a\nname: B\n",
            "notes/c.yaml": "id: a\nname: C\n",
            "notes/d.yaml": "id: d\nname: D\n",
        }
    )
    del files["docs/doc-1.yaml"]
    del files["docs/doc-2.yaml"]
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "duplicate_ids") == 2
    assert dig(result.data, "sync", "duplicate_files") == 0
    items = [
        dig(item, "path")
        for item in as_yaml_list(dig(result.data, "sync", "items"))
        if dig(item, "kind") == "duplicate_ids"
    ]
    assert items == [
        "a: rules（docs/a.yaml）・rules（docs/b.yaml）",
        "a: rules（docs/a.yaml）・notes（notes/c.yaml）",
    ]
    assert not any(
        "notes/d.yaml" in contents(dig(item, "path"))
        for item in as_yaml_list(dig(result.data, "sync", "items"))
    )


def test_normal_when_common_key_type_mismatch(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """共通のキーの値が宣言した型に合わない文書とキーを、同期の件数と内訳で返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": RULES_CONFIG,
            "docs/a.yaml": "id: a\nname: 2024\n",
            # `port` の文字列 `"8080"` は数値に変えず、型に合わないものとして数える
            "docs/b.yaml": 'id: b\nname: B\ntags: x\nport: "8080"\n',
            "docs/c.yaml": "id: c\nname: C\ntags: [x]\nport: 8080\n",
        }
    )
    del files["docs/doc-1.yaml"]
    del files["docs/doc-2.yaml"]
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "mismatched_common_keys") == 3
    assert [
        (dig(item, "kind"), dig(item, "path"))
        for item in as_yaml_list(dig(result.data, "sync", "items"))
    ] == [
        ("mismatched_common_keys", "rules: a: name（int）"),
        ("mismatched_common_keys", "rules: b: tags（str）"),
        ("mismatched_common_keys", "rules: b: port（str）"),
    ]
    assert dig(result.data, "sync", "missing_refs") == 0
    assert dig(result.data, "sync", "unindexed_files") == 0
    assert dig(result.data, "sync", "missing_body_files") == 0
    assert dig(result.data, "sync", "unresolved_related") == 0
    assert dig(result.data, "sync", "duplicate_files") == 0
    assert dig(result.data, "sync", "duplicate_ids") == 0


def test_normal_when_nested_index_and_exclude_path(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """直下の管理用の YAML で、深い管理用の YAML の範囲と exclude のパスを数えない（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    root_row = (
        "  - id: root\n"
        "    paths: [files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
        "    exclude: ['docs/pr/**']\n"
    )
    src_row = (
        "  - id: src\n"
        "    paths: [src/files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
    )
    files.update(
        {
            "project-index.yaml": sample_config_text(root_row + src_row, version="3"),
            "files.yaml": (
                "files:\n"
                "  - path: project-index.yaml\n"
                "  - path: schemas/files.schema.yaml\n"
                "  - path: schemas/sample.schema.yaml\n"
            ),
            "src/b.py": "b = 2\n",
            "docs/pr/1/README.md": "# PR 1\n",
        }
    )
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "unindexed_files") == 1
    assert [dig(item, "path") for item in as_yaml_list(dig(result.data, "sync", "items"))] == [
        "src: src/b.py"
    ]


def test_normal_when_related_unresolved(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
) -> None:
    """どの文書にも当たらない関連を、同期の件数と内訳で返す（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    files.update(
        {
            "src/files.yaml": (
                "files:\n"
                "  - path: a.py\n"
                "    related:\n"
                "      - {to: src/b.py, type: tests}\n"
                "      - {to: src/z.py, type: tests}\n"
                "      - {to: other-doc, type: tests, source: other}\n"
                "  - path: b.py\n"
            ),
            "src/a.py": "a = 1\n",
            "src/b.py": "b = 2\n",
        }
    )
    sample = make_source("sample", files, git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert dig(result.data, "sync", "unresolved_related") == 1
    paths = [str(dig(item, "path")) for item in as_yaml_list(dig(result.data, "sync", "items"))]
    assert paths == ["src: src/a.py: src/z.py"]
    assert not any("src/b.py" in path or "other-doc" in path for path in paths)


def test_normal_when_records_schema_mismatch(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """records の行のスキーマが行に合わなければ、その行の schema を違反にする（正常系）。"""
    # 準備
    env = make_server(make_source("sample"))
    before = env.handlers.registry.statuses()
    folder = tmp_path / "mismatch"
    folder.mkdir()
    (folder / "project-index.yaml").write_text(
        "name: mismatch\n"
        "documents:\n"
        "  - id: docs\n"
        "    paths: [files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n",
        encoding="utf-8",
    )
    (folder / "schemas").mkdir()
    (folder / "schemas" / "files.schema.yaml").write_text(
        "title: file\ntype: object\nrequired: [files]\nproperties:\n  files:\n    type: array\n",
        encoding="utf-8",
    )
    (folder / "files.yaml").write_text("files:\n  - path: a.md\n", encoding="utf-8")
    (folder / "a.md").write_text("# a\n", encoding="utf-8")
    # 実行
    result = env.call_admin("check_project", path=str(folder), format="json")
    # 検証
    violations = as_yaml_list(result.data["violations"])
    assert [dig(item, "path") for item in violations] == ["documents[0].schema"]
    assert "properties.files.items" in contents(dig(violations, 0, "rule"))
    assert "sync" not in result.data
    assert env.handlers.registry.statuses() == before


def test_normal_when_config_has_violations(
    tmp_path: Path, make_server: Callable[..., ServerEnv]
) -> None:
    """スキーマに違反する設定と、書く前の `config` の違反を返す（正常系）。"""
    # 準備
    env = make_server()
    folder = tmp_path / "draft"
    folder.mkdir()
    (folder / "project-index.yaml").write_text(
        "name: draft\ndocuments:\n  - id: sample\n    paths: [docs/*.yaml]\n"
        "    schema: schemas/none.schema.yaml\n",
        encoding="utf-8",
    )
    broken = "name: draft\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"
    # 実行
    result = env.call_admin("check_project", path=str(folder), config=broken, format="json")
    # 検証
    assert any(
        dig(item, "path") == "documents[0].paths"
        for item in as_yaml_list(dig(result.data, "violations"))
    )
    assert "sync" not in result.data


def test_normal_when_config_legacy(tmp_path: Path, make_server: Callable[..., ServerEnv]) -> None:
    """前の形式のキーを持つ設定の違反と、設定のバージョンが古いことを返す（正常系）。"""
    # 準備
    env = make_server()
    legacy = (
        'version: "1"\n'
        "name: legacy\n"
        "documents:\n"
        "  - id: notes\n"
        "    paths: [docs/*.md]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    type: markdown\n"
        "    defaults:\n"
        "      - paths: [docs/**]\n"
        "        tags: [doc]\n"
        "  - id: rules\n"
        "    paths: [docs/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    metadata:\n"
        "      name: {type: ref, field: title}\n"
    )
    # 実行
    result = env.call_admin("check_project", path=str(tmp_path), config=legacy, format="json")
    # 検証
    paths = {str(dig(item, "path")) for item in as_yaml_list(dig(result.data, "violations"))}
    assert {"documents[0].type", "documents[0].defaults", "documents[1].metadata.name"} <= paths
    assert result.data["version_state"] == "old"
    assert result.data["config_version"] == "1"


def test_normal_when_legacy_config_name(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """project-index.yaml が無く dev-docs.yaml があるフォルダは dev-docs.yaml を検査する（正常系）。"""
    # 準備
    files = sample_file_set()
    files["dev-docs.yaml"] = files.pop("project-index.yaml")
    legacy = make_source("legacy", files, git=False, config_names=("dev-docs.yaml",))
    env = make_server(make_source("sample"))
    # 実行
    result = env.call_admin("check_project", path=str(legacy.folder), format="json")
    (legacy.folder / "project-index.yaml").write_text(
        sample_config_text(name="renamed", extra="  - id: broken\n"), encoding="utf-8"
    )
    renamed = env.call_admin("check_project", path=str(legacy.folder), format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert result.data["path"] == str(legacy.folder)
    assert not renamed.is_error
    assert any(
        str(dig(item, "path")).startswith("documents[1]")
        for item in as_yaml_list(dig(renamed.data, "violations"))
    )


def test_error_when_config_not_found(tmp_path: Path, make_server: Callable[..., ServerEnv]) -> None:
    """project-index.yaml の無いフォルダを指すと断る（異常系）。"""
    # 準備
    env = make_server()
    folder = tmp_path / "empty"
    folder.mkdir()
    # 実行
    result = env.call_admin("check_project", path=str(folder))
    # 検証
    assert result.is_error
    assert result.text.startswith("ConfigNotFoundError")
    assert str(folder / "project-index.yaml") in result.text


def test_error_when_config_unparsable(
    tmp_path: Path, make_server: Callable[..., ServerEnv]
) -> None:
    """読めない config を渡すと、行と理由を返して断る（異常系）。"""
    # 準備
    env = make_server()
    # 実行
    result = env.call_admin("check_project", path=str(tmp_path), config="name: [")
    # 検証
    assert result.is_error
    assert result.text.startswith("ConfigParseError")


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        pytest.param(".", {}, id="relative"),
        pytest.param("~/sample", {}, id="home"),
        pytest.param(".", {"config": "name: draft\n"}, id="relative-with-config"),
    ],
)
def test_error_when_path_not_absolute(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    extra: dict[str, str],
) -> None:
    """絶対パスでない path を、サーバーの作業場所を基準に解決せずに断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    env = make_server(sample)
    monkeypatch.chdir(sample.folder)
    # 実行
    result = env.call_admin("check_project", path=path, **extra)
    # 検証
    assert result.is_error
    assert result.text.startswith("InvalidArgumentError")
    assert "path: path" in result.text
    assert f"'{path}' は絶対パスではありません" in result.text
    assert "絶対パスで指定してください" in result.text


def test_normal_when_alias_and_nav_checked(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    alias_file_set: Callable[..., dict[str, str]],
) -> None:
    """エイリアスのキーの違反と、どの文書にも当たらない nav の条件を返す（正常系）。"""
    # 準備
    sample = make_source("sample", alias_file_set(NONE_NAV, broken=True), git=False)
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    alias_violations = [
        item
        for item in as_yaml_list(dig(result.data, "violations"))
        if dig(item, "path") == "aliases"
    ]
    assert not result.is_error
    assert len(alias_violations) == 1
    assert dig(alias_violations, 0, "doc") == "terms/broken.yaml"
    assert "文字列か文字列の並び" in contents(dig(alias_violations, 0, "rule"))
    assert len(as_yaml_list(dig(result.data, "warnings"))) == 1
    assert "none" in contents(dig(result.data, "warnings", 0, "rule"))
    assert result.data["alias_schema_version"] == ALIAS_SCHEMA_VERSION


def test_normal_when_schema_from_other_source(
    tmp_path: Path,
    make_schemas_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    ref_config_text: Callable[..., str],
) -> None:
    """documents[].schema で指したほかの配信元のリビジョンのスキーマを読み、違反 0 件を返す（正常系）。"""
    # 準備
    schemas = make_schemas_source({"schemas/note.schema.yaml": "title: [壊れた\n"})
    env = make_server(schemas)
    folder = tmp_path / "sample"
    folder.mkdir()
    (folder / "project-index.yaml").write_text(
        ref_config_text(
            "sample",
            [{"source": "schemas", "path": "schemas/note.schema.yaml", "ref": "v1"}],
        ),
        encoding="utf-8",
    )
    # 実行
    result = env.call_admin("check_project", path=str(folder), format="json")
    # 検証
    assert result.data.get("violations", []) == []


def test_normal_when_schema_ref_not_found(
    tmp_path: Path,
    make_schemas_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    ref_config_text: Callable[..., str],
) -> None:
    """documents[].schema の参照先の配信元・リビジョン・パスが見つからないとき、その行の schema を違反にする（正常系）。"""
    # 準備
    schemas = make_schemas_source({"notes/a.yaml": "id: a\n"})
    env = make_server(schemas)
    before = env.handlers.registry.statuses()
    folder = tmp_path / "sample"
    folder.mkdir()
    (folder / "project-index.yaml").write_text(
        ref_config_text(
            "sample",
            [
                {"source": "nothing", "path": "schemas/note.schema.yaml", "ref": "v1"},
                {"source": "schemas", "path": "schemas/note.schema.yaml", "ref": "v9"},
                {"source": "schemas", "path": "schemas/none.schema.yaml", "ref": "v1"},
            ],
        ),
        encoding="utf-8",
    )
    # 実行
    result = env.call_admin("check_project", path=str(folder), format="json")
    # 検証
    assert [
        (dig(item, "path"), dig(item, "rule"))
        for item in as_yaml_list(dig(result.data, "violations"))
    ] == [
        ("documents[0].schema", "配信元 nothing が端末の設定にありません"),
        ("documents[1].schema", "配信元 schemas に v9 がありません"),
        ("documents[2].schema", "v1 に schemas/none.schema.yaml がありません"),
    ]
    assert env.handlers.registry.statuses() == before


def _node_config(name: str, paths_base: str, paths: str) -> str:
    """ノードのフォルダに置く、paths_base を持つ配信元の設定の YAML を作る。"""
    return (
        f"name: {name}\n"
        f"paths_base: {paths_base}\n"
        "documents:\n"
        "  - id: note\n"
        f"    paths: {paths}\n"
        "    schema: note.schema.yaml\n"
    )


def test_normal_when_paths_base_or_paths_out_of_range(
    git_repo: Callable[..., Path],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """paths_base が設定ファイルのフォルダより上でない・リポジトリの直下より上を指す違反と、paths が基準のフォルダの外を指す違反を返す（正常系）。"""
    # 準備
    schema = "title: note\ntype: object\n"
    in_range = "[docs/knowhow/*.yaml, content/node-docs/shared/*.yaml]"
    repo = git_repo(
        {
            "content/node-docs/brain/project-index.yaml": _node_config(
                "brain",
                "sub",
                "[docs/knowhow/*.yaml, content/node-docs/shared/*.yaml, ../outside/*.yaml]",
            ),
            "content/node-docs/brain/note.schema.yaml": schema,
            "content/node-docs/brain/sub/.keep": "",
            "content/node-docs/edge/project-index.yaml": _node_config(
                "edge", "../../../..", in_range
            ),
            "content/node-docs/edge/note.schema.yaml": schema,
            "content/node-docs/ok/project-index.yaml": _node_config("ok", "../../..", in_range),
            "content/node-docs/ok/note.schema.yaml": schema,
        },
        name="nodes",
    )
    env = make_server(make_source("sample"))
    before = env.handlers.registry.statuses()
    nodes = repo / "content" / "node-docs"
    # 実行
    brain = env.call_admin(
        "check_project", path=str(nodes / "brain" / "project-index.yaml"), format="json"
    )
    edge = env.call_admin(
        "check_project", path=str(nodes / "edge" / "project-index.yaml"), format="json"
    )
    ok = env.call_admin(
        "check_project", path=str(nodes / "ok" / "project-index.yaml"), format="json"
    )
    # 検証
    assert sorted(
        (dig(v, "path"), dig(v, "rule")) for v in as_yaml_list(dig(brain.data, "violations"))
    ) == [
        ("documents[0].paths[2]", "配信元の外を指しています: ../outside/*.yaml"),
        ("paths_base", "設定ファイルのフォルダかそれより上のフォルダを指してください: sub"),
    ]
    assert [
        (dig(v, "path"), dig(v, "rule")) for v in as_yaml_list(dig(edge.data, "violations"))
    ] == [("paths_base", "リポジトリの外を指しています: ../../../..")]
    assert "violations" not in ok.data or ok.data["violations"] == []
    assert env.handlers.registry.statuses() == before


def test_normal_when_disk_storage(
    make_local_source: Callable[..., SourceSpec],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """storage_type: disk と設定のファイルの絶対パスで、commit していない配信元を検査する（正常系）。"""
    # 準備（company は端末の設定に行が無い）
    company = make_local_source()
    env = make_server(make_source("sample"))
    config = str(company.config[0])
    # 実行
    result = env.call_admin("check_project", path=config, storage_type="disk", format="json")
    # 検証
    assert not result.is_error
    assert "violations" not in result.data
    assert dig(result.data, "sync", "unindexed_files") == 0
    assert "items" not in contents(dig(result.data, "sync"))


def test_normal_when_local_files_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """コミットする運用の配信元でも *.local.* の名前のファイルを索引に無いファイルに数えない（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_file_set(0))
    write_files(sample.folder, {"src/settings.local.json": "{}\n"})
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    assert not result.is_error
    assert dig(result.data, "sync", "unindexed_files") == 0
    assert "items" not in contents(dig(result.data, "sync"))


def test_normal_when_git_file_and_ignored_files(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_sync_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> None:
    """ワークツリーの .git のファイルと、Git の配信元で Git が無視するファイルを数えない（正常系）。"""
    # 準備
    files = sample_sync_file_set(0)
    root_row = (
        "  - id: root\n"
        "    paths: [files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
    )
    src_row = (
        "  - id: src\n"
        "    paths: [src/files.yaml]\n"
        "    schema: schemas/files.schema.yaml\n"
        "    records: files\n"
        "    body_file: path\n"
    )
    files.update(
        {
            "project-index.yaml": sample_config_text(root_row + src_row, version="3"),
            ".gitignore": ".pytest_cache/\ndist/\n",
            "files.yaml": (
                "files:\n"
                "  - path: .gitignore\n"
                "  - path: project-index.yaml\n"
                "  - path: schemas/files.schema.yaml\n"
                "  - path: schemas/sample.schema.yaml\n"
            ),
        }
    )
    sample = make_source("sample", files)
    worktree = add_worktree(sample.folder, "x")
    write_files(
        worktree,
        {".pytest_cache/x": "x\n", "dist/app.js": "app\n", "docs/new.md": "# new\n"},
    )
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(worktree), format="json")
    # 検証
    assert not result.is_error
    assert (worktree / ".git").is_file()
    assert dig(result.data, "sync", "unindexed_files") == 1
    assert [dig(item, "path") for item in as_yaml_list(dig(result.data, "sync", "items"))] == [
        "root: docs/new.md"
    ]


DIRECT_FILES = {
    "schemas/note.schema.yaml": NOTE_SCHEMA,
    "schemas/rule.schema.yaml": DIRECT_RULE_SCHEMA,
    "scripts/list.py": NOTE_LIST_SCRIPT,
    "notes/n1.yaml": "id: n1\nname: メモ 1\n",
}


@pytest.mark.parametrize(
    ("config", "expected_violations", "expected_warnings"),
    [
        pytest.param(
            direct_commit_config().replace("kinds: [note]", "kinds: note"),
            {"direct_commit.kinds": "型が違う（期待: array）"},
            {},
            id="type",
        ),
        pytest.param(
            direct_commit_config(kinds=("note", "meme")),
            {"direct_commit.kinds[1]": "meme は documents[] に無く、直コミットを断る"},
            {"direct_commit.branch": "develop を指すワークツリーが無いため、直コミットは断られる"},
            id="missing-kind",
        ),
        pytest.param(
            direct_commit_config(kinds=("note", '{id: rule, body: "false"}')),
            {"direct_commit.kinds[1].body": "型が違う（期待: boolean）"},
            {},
            id="body-type",
        ),
        pytest.param(
            direct_commit_config(kinds=("note", "{id: memo, body: false}")),
            {"direct_commit.kinds[1]": "memo は documents[] に無く、直コミットを断る"},
            {"direct_commit.branch": "develop を指すワークツリーが無いため、直コミットは断られる"},
            id="missing-object-kind",
        ),
    ],
)
def test_normal_when_direct_commit_checked(
    config: str,
    expected_violations: dict[str, str],
    expected_warnings: dict[str, str],
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """直コミットの設定を検査する（正常系）。"""
    # 準備
    sample = make_source(
        "sample", {"project-index.yaml": direct_commit_config(), **DIRECT_FILES}, branch="master"
    )
    env = make_server(sample)
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), config=config, format="json")
    # 検証
    violations = {
        dig(item, "path"): dig(item, "rule")
        for item in as_yaml_list(dig(result.data, "violations"))
    }
    warnings = {
        dig(item, "path"): dig(item, "rule")
        for item in as_yaml_list(result.data.get("warnings", []))
    }
    assert not result.is_error, result.text
    assert violations == expected_violations
    assert warnings == expected_warnings


def test_normal_when_search_exclude_invalid(
    tmp_path: Path, make_server: Callable[..., ServerEnv]
) -> None:
    """比べ方の一覧に無い比べ方と、比べられない項目を持つ search_exclude を違反として返却する（正常系）。"""
    # 準備
    env = make_server()
    folder = tmp_path / "draft"
    (folder / "schemas").mkdir(parents=True)
    (folder / "schemas" / "sample.schema.yaml").write_text(
        "type: object\nproperties:\n  id: {type: string}\n", encoding="utf-8"
    )
    config = (
        "name: draft\n"
        "documents:\n"
        "  - id: assets\n"
        "    paths: [assets/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    search_exclude: {field: status, op: like, values: [inactive]}\n"
        "  - id: notes\n"
        "    paths: [notes/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
        "    search_exclude: {field: body, op: contains, values: [廃止]}\n"
    )
    (folder / "project-index.yaml").write_text(config, encoding="utf-8")
    # 実行
    result = env.call_admin("check_project", path=str(folder), format="json")
    # 検証
    paths = [dig(item, "path") for item in as_yaml_list(dig(result.data, "violations"))]
    assert "documents[0].search_exclude.op" in paths
    assert "documents[1].search_exclude.field" in paths


def test_normal_when_row_violation(
    tmp_path: Path,
    make_server: Callable[..., ServerEnv],
    write_files: Callable[[Path, dict[str, str]], None],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """行に閉じる違反を違反として返却し、配信で除外する行を添える（正常系）。"""
    # 準備
    env = make_server()
    folder = tmp_path / "partial"
    write_files(folder, partial_file_set())
    both = tmp_path / "both"
    write_files(both, partial_file_set())
    config = (both / "project-index.yaml").read_text(encoding="utf-8")
    (both / "project-index.yaml").write_text(
        config.replace("    paths: [rules/*.yaml]\n", "", 1), encoding="utf-8"
    )
    # 実行
    result = env.call_admin("check_project", path=str(folder), format="json")
    markdown = env.call_admin("check_project", path=str(folder))
    with_source = env.call_admin("check_project", path=str(both), format="json")
    # 検証
    schema_items = [
        item
        for item in as_yaml_list(dig(result.data, "violations"))
        if dig(item, "path") == "documents[1].schema"
    ]
    assert schema_items
    excluded = as_yaml_list(result.data["excluded_rows"])
    assert [(dig(row, "index"), dig(row, "kind")) for row in excluded] == [(1, "specs")]
    assert dig(excluded, 0, "errors", 0) == f"documents[1].schema: {dig(schema_items, 0, 'rule')}"
    assert "配信では次の行だけを除外します" in markdown.text
    assert "- documents[1]（specs）" in markdown.text
    assert "documents[0].paths" in [
        dig(item, "path") for item in as_yaml_list(dig(with_source.data, "violations"))
    ]
    assert "excluded_rows" not in with_source.data


SQLITE_VIOLATION_ROWS = (
    "  - id: memos_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: memos\n"
    "      columns: [{name: id, description: ID}]\n"
    "  - id: bad_column\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
    "    metadata: {name: heading}\n"
    "  - id: missing_db\n"
    "    sqlite:\n"
    "      file: data/missing.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
)
BOTH_ROW = (
    "  - id: both\n"
    "    paths: [docs/*.yaml]\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
)


def test_normal_when_sqlite_row_violations(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
) -> None:
    """SQLite の表を指す行のファイル・表・列の欠けを違反にし、上限を超えた行を警告にする（正常系）。"""
    from tests.integration.server.conftest import NOTES_DB_ROW, sqlite_files, write_notes_db

    # 準備
    source = make_source("sample", sqlite_files(SQLITE_VIOLATION_ROWS, limit=1))
    worktree = add_worktree(source.folder, "x")
    db = write_notes_db(source.folder)
    before = db.read_bytes()
    env = make_server()
    both_config = sample_config_text(NOTES_DB_ROW.format(limit="") + BOTH_ROW)
    # 実行
    result = env.call_admin("check_project", path=str(worktree), format="json")
    both = env.call_admin("check_project", path=str(worktree), config=both_config, format="json")
    # 検証
    paths = [dig(item, "path") for item in as_yaml_list(dig(result.data, "violations"))]
    assert "documents[2].sqlite.table" in paths
    assert "documents[3].metadata.name" in paths
    assert "documents[4].sqlite.file" in paths
    assert [dig(item, "path") for item in as_yaml_list(dig(result.data, "warnings"))] == [
        "documents[1].sqlite.limit"
    ]
    assert [dig(item, "path") for item in as_yaml_list(dig(both.data, "violations"))] == [
        "documents[2]"
    ]
    assert db.read_bytes() == before


def test_normal_when_folder_depth_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_config_text: Callable[..., str],
) -> None:
    """1 以上の整数でない folder_depth を、入れ子の項目を含めて違反として返却する（正常系）。"""
    # 準備
    source = make_source("sample")
    env = make_server(source)
    # 実行
    result = env.call_admin(
        "check_project",
        path=str(source.folder),
        config=sample_config_text(FOLDER_DEPTH_NAV),
        format="json",
    )
    # 検証
    violations = as_yaml_list(dig(result.data, "violations"))
    assert sorted(str(dig(item, "path")) for item in violations) == [
        "nav.tabs[0].items[0].auto.folder_depth",
        "nav.tabs[0].items[1].auto.folder_depth",
        "nav.tabs[0].items[2].auto.folder_depth",
        "nav.tabs[0].items[3].auto.folder_depth",
        "nav.tabs[0].items[5].items[0].auto.folder_depth",
    ]
    assert all(dig(item, "rule") for item in violations)


@pytest.mark.parametrize(
    ("folder", "option", "path"),
    [
        pytest.param("sample", "--show-toplevel", "config[0]", id="top_level"),
        pytest.param("sample", "--git-common-dir", "config[0]", id="main_repo"),
        pytest.param("shared", "--show-toplevel", "documents[1].schema", id="schema_ref"),
    ],
)
def test_normal_when_git_times_out(
    folder: str,
    option: str,
    path: str,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    time_out_git: TimeOutGit,
) -> None:
    """git の時間切れを、設定の誤りではなく一時的な失敗の違反として返却する（正常系）。"""
    # 準備
    sample = make_source("sample", shared_ref_files("sample", "specs"))
    shared = make_source("shared")
    folders = {"sample": sample.folder, "shared": shared.folder}
    timeouts = time_out_git(
        lambda args, cwd: cwd == folders[folder] and option in args,
        interval=NO_RETRY_SEC,
        started=False,
    )
    env = make_server(sample, shared)
    env.wait_background()
    before = env.source_statuses()["sample"]
    timeouts.start()
    # 実行
    result = env.call_admin("check_project", path=str(sample.folder), format="json")
    # 検証
    after = env.source_statuses()["sample"]
    [violation] = objects(result.data["violations"])
    assert violation["path"] == path
    assert option in str(violation["rule"])
    assert "timeouts.git_sec を超えたため止めました" in str(violation["rule"])
    assert str(violation["rule"]).endswith("もう一度検査してください")
    assert "script_errors" not in result.data
    assert after == before
    assert after["status"] == "serving"
    assert "retry_reason" not in after


def test_normal_when_json_column_schema_violations(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
    sample_config_text: Callable[..., str],
) -> None:
    """JSON 列の構造の誤った宣言を、列のキーのパスと理由つきの違反にする（正常系）。"""
    from tests.integration.server.conftest import (
        JSON_COLUMNS,
        json_columns_row,
        json_notes_files,
        write_json_notes_db,
    )

    # 準備
    good_row = json_columns_row("good_json", JSON_COLUMNS["tree"])
    bad_row = json_columns_row(
        "bad_json",
        {
            "name": "title",
            "type": "text",
            "description": "タイトル",
            "json": {"schema": {"type": "string"}},
        },
        {
            "name": "stats",
            "type": "json",
            "description": "統計",
            "json": {"schema": {"type": "count"}},
        },
        {
            "name": "actions",
            "type": "json",
            "description": "操作",
            "json": {"schema": {"$ref": "#/$defs/none"}},
        },
        {
            "name": "labels",
            "type": "json",
            "description": "ラベル",
            "json": {"schema": {"$ref": "other.yaml"}},
        },
    )
    no_schema_row = json_columns_row(
        "no_schema", {"name": "stats", "type": "json", "description": "統計", "json": {}}
    )
    source = make_source("sample", json_notes_files(good_row + bad_row))
    worktree = add_worktree(source.folder, "x")
    write_json_notes_db(source.folder)
    env = make_server()
    # 実行
    result = env.call_admin("check_project", path=str(worktree), format="json")
    no_schema = env.call_admin(
        "check_project",
        path=str(worktree),
        config=sample_config_text(good_row + bad_row + no_schema_row),
        format="json",
    )
    # 検証
    rules = {str(item["path"]): str(item["rule"]) for item in objects(result.data["violations"])}
    assert sorted(rules) == [
        "documents[2].sqlite.columns[1].json",
        "documents[2].sqlite.columns[2].json.schema",
        "documents[2].sqlite.columns[3].json.schema",
        "documents[2].sqlite.columns[4].json.schema",
    ]
    assert rules["documents[2].sqlite.columns[1].json"] == "type が json の列だけに記載できます"
    assert "スキーマが正しくありません" in rules["documents[2].sqlite.columns[2].json.schema"]
    assert rules["documents[2].sqlite.columns[3].json.schema"] == (
        "$ref は宣言の $defs にある定義だけを指せます: #/$defs/none"
    )
    assert rules["documents[2].sqlite.columns[4].json.schema"] == (
        "$ref は宣言の $defs にある定義だけを指せます: other.yaml"
    )
    assert [(row["index"], row["kind"]) for row in objects(result.data["excluded_rows"])] == [
        (2, "bad_json")
    ]
    [violation] = objects(no_schema.data["violations"])
    assert violation["path"] == "documents[3].sqlite.columns[1].json.schema"
    assert violation["rule"] == "必須のキーが無い"
    assert "excluded_rows" not in no_schema.data
