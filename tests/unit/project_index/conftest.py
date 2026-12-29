from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from project_index.features.access.types import Target
from project_index.features.convert.service import ConvertService
from project_index.features.documents.store import DocumentStore
from project_index.features.documents.types import Document
from project_index.features.history import query as query_module
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.query import load_terminal_config
from project_index.features.settings.types import (
    SourceEntry,
    SourceScope,
    SourceStatus,
    TerminalConfig,
)
from project_index.features.sources.config_rows import columns_schema
from project_index.features.sources.registry import SourceRegistry
from project_index.features.sources.types import (
    DirectCommitConfig,
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.integrations import git as git_module
from project_index.integrations.git import GitError
from project_index.main import build_handlers
from project_index.shared.errors import UnknownSourceError
from project_index.shared.settings import load_settings
from project_index.shared.yaml_io import dump_roundtrip, load_roundtrip

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from project_index.features.prompt_doc.runtime import PromptSet
    from project_index.server.deps import Handlers
    from project_index.shared.json_types import YamlObject

SAMPLE_SCHEMA = (
    "title: rule\n"
    "type: object\n"
    "properties:\n"
    "  id: {type: string}\n"
    "  name: {type: string}\n"
    "required: [id, name]\n"
)

SAMPLE_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
)


SETTINGS_ENV_NAMES = (
    "PROJECT_INDEX_CONFIG",
    "PROJECT_INDEX_PORT",
    "PROJECT_INDEX_STATE_DIR",
    "PROJECT_INDEX_LOG_LEVEL",
    "PROJECT_INDEX_PROMPTS_DIR",
)


@pytest.fixture(autouse=True)
def _clean_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """開発の端末の環境変数が Settings に入らないよう、Settings が参照する環境変数を空にする。"""
    for name in SETTINGS_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sample_files() -> dict[str, str]:
    """検証を通る最小の配信元のファイル一式（設定・スキーマ・文書 2 件）を返す。"""
    return {
        "project-index.yaml": SAMPLE_CONFIG,
        "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
        "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
        "docs/rule/doc-2.yaml": "id: doc-2\nname: 文書 2\n",
    }


type GitMatch = Callable[[Sequence[str], Path], bool]
# 該当する git の呼び出しを時間切れにし、その引数の並びを返却する関数
type TimeOutGit = Callable[[GitMatch], list[list[str]]]


def git_timeout(*args: str) -> GitError:
    """待ち時間の上限を超えた git の例外を作る。"""
    return GitError(
        list(args),
        -1,
        "30 秒・設定のキー timeouts.git_sec を超えたため止めました",
        timed_out=True,
        limit_sec=30,
        limit_key="timeouts.git_sec",
    )


@pytest.fixture
def time_out_git(monkeypatch: pytest.MonkeyPatch) -> TimeOutGit:
    """指定した git の呼び出しのみを時間切れにする関数を返す（時間切れにした呼び出しの引数の並びを返却する）。"""
    real = git_module.run_git

    def _time_out(matches: GitMatch) -> list[list[str]]:
        calls: list[list[str]] = []

        def run_git(
            args: Sequence[str],
            *,
            cwd: Path,
            binary: bool = False,
            timeout: float | None = None,
            limit_key: str = "timeouts.git_sec",
        ) -> str | bytes:
            if matches(args, cwd):
                calls.append(list(args))
                raise git_timeout(*args)
            return real(args, cwd=cwd, binary=binary, timeout=timeout, limit_key=limit_key)

        for module in (git_module, query_module):
            monkeypatch.setattr(module, "run_git", run_git)
        return calls

    return _time_out


@pytest.fixture
def set_timeouts() -> Generator[Callable[..., None]]:
    """プロセスの待ち時間の上限を差し替える関数を返し、テストの後に既定値へ戻す。"""
    from project_index.shared.timeouts import Timeouts, configure_timeouts

    def _set(**values: float) -> None:
        configure_timeouts(Timeouts.model_validate(values))

    yield _set
    configure_timeouts(Timeouts())


@pytest.fixture
def make_terminal_config(tmp_path: Path) -> Callable[..., TerminalConfig]:
    """端末の設定を作る関数を返す。"""

    def _make(**overrides: object) -> TerminalConfig:
        state_dir = cast("Path", overrides.pop("state_dir", tmp_path / "state"))
        values: dict[str, object] = {
            "file": tmp_path / "settings.yaml",
            "version": "2",
            "clone": tmp_path / "clone",
            "state_dir": state_dir,
            "log_dir": state_dir / "logs",
            "listen_port": 8786,
            "log_level": "INFO",
        }
        values.update(overrides)
        return cast("Callable[..., TerminalConfig]", TerminalConfig)(**values)

    return _make


@pytest.fixture
def make_entry() -> Callable[..., SourceEntry]:
    """端末の設定の `sources[]` の行を作る関数を返す。"""

    def _make(
        config: str | list[str], *, source_id: str | None = None, **overrides: object
    ) -> SourceEntry:
        paths = [config] if isinstance(config, str) else config
        scope = overrides.pop("scope", SourceScope())
        return SourceEntry.model_validate(
            {"id": source_id, "config": paths, "scope": scope, **overrides}
        )

    return _make


@pytest.fixture
def make_source_config() -> Callable[..., SourceConfig]:
    """配信元の設定を作る関数を返す。"""

    def _make(**overrides: object) -> SourceConfig:
        values: dict[str, object] = {
            "name": "sample",
            "documents": [
                DocumentTable(
                    id="rules",
                    paths=["docs/rule/*.yaml"],
                    schema_path="schemas/rule.schema.yaml",
                )
            ],
        }
        values.update(overrides)
        return cast("Callable[..., SourceConfig]", SourceConfig)(**values)

    return _make


@pytest.fixture
def make_served_source(
    tmp_path: Path, make_source_config: Callable[..., SourceConfig]
) -> Callable[..., ServedSource]:
    """配信中の配信元を作る関数を返す。"""

    def _make(**overrides: object) -> ServedSource:
        root = cast("Path", overrides.pop("root", tmp_path / "sample"))
        values: dict[str, object] = {
            "id": "sample",
            "root": root,
            "config_files": [root / "project-index.yaml"],
            "config": make_source_config(),
            "is_git": False,
            "repo_root": None,
            "scope_read": [],
            "scope_write": [str(root)],
            "worktree_globs": [],
            "schemas": {},
        }
        values.update(overrides)
        # SQLite の表の行のスキーマは、配信元の組み立てと同じく列の説明から作る
        config = cast("SourceConfig", values["config"])
        rows = {row.id: columns_schema(row) for row in config.documents if row.sqlite is not None}
        values["schemas"] = {**rows, **cast("dict[str, YamlObject]", values["schemas"])}
        return cast("Callable[..., ServedSource]", ServedSource)(**values)

    return _make


@pytest.fixture
def make_status() -> Callable[..., SourceStatus]:
    """配信元の状態を作る関数を返す。"""

    def _make(
        source_id: str, index: int, status: str = "serving", **overrides: object
    ) -> SourceStatus:
        return SourceStatus(id=source_id, index=index, status=status, **overrides)  # pyright: ignore[reportArgumentType]

    return _make


@pytest.fixture
def make_script() -> Callable[..., ScriptEntry]:
    """スクリプトの行を作る関数を返す。"""

    def _make(script_id: str, *run: str) -> ScriptEntry:
        return ScriptEntry(id=script_id, run=list(run))

    return _make


@pytest.fixture
def make_handlers(make_terminal_config: Callable[..., TerminalConfig]) -> Callable[..., Handlers]:
    """指定した部品だけ偽物にした配線済みの関数を作る関数を返す。"""
    import dataclasses
    import threading

    from project_index.features.lifecycle.control import RestartControl
    from project_index.features.write.locks import WriteGates
    from project_index.server.deps import Handlers
    from project_index.shared.background import BackgroundGate
    from project_index.shared.runtime import ExecutionSlots

    def _make(**overrides: object) -> Handlers:
        values: dict[str, object] = {field.name: None for field in dataclasses.fields(Handlers)}
        values.update(
            {
                "terminal": make_terminal_config(),
                "settings_lock": threading.Lock(),
                "reload_sources": _no_reload,
                "gate": BackgroundGate(),
                "slots": ExecutionSlots(),
                "write_gates": WriteGates(),
                "restart": RestartControl(),
            }
        )
        values.update(overrides)
        return cast("Callable[..., Handlers]", Handlers)(**values)

    return _make


@pytest.fixture
def bundled_prompts() -> PromptSet:
    """同梱したプロンプトの YAML を、サーバーが描画する全ての ID で読んだ一式を返す。"""
    from project_index.features.prompt_doc.runtime import DEFAULT_PROMPTS_DIR, load_prompts
    from project_index.server.mcp.prompt_ids import mcp_prompt_ids

    return load_prompts(DEFAULT_PROMPTS_DIR, required=mcp_prompt_ids())


@pytest.fixture
def make_mcp_handlers(
    make_handlers: Callable[..., Handlers], bundled_prompts: PromptSet
) -> Callable[..., Handlers]:
    """同梱したプロンプトの一式を持たせ、指定した部品だけ偽物にした配線済みの関数を作る関数を返す。"""

    def _make(**overrides: object) -> Handlers:
        return make_handlers(
            **{
                "prompts": bundled_prompts,
                "registry": SourceRegistry(exclusion_check=search_exclude_violations),
                **overrides,
            }
        )

    return _make


class FakeRegistry(SourceRegistry):
    """決めた配信元を返す配信元の一覧の偽物。"""

    def __init__(self, sources: list[ServedSource]) -> None:
        super().__init__(exclusion_check=search_exclude_violations)
        self._sources = sources

    def served(self) -> list[ServedSource]:
        return list(self._sources)

    def get(self, source_id: str) -> ServedSource:
        matches = [source for source in self._sources if source.id == source_id]
        if not matches:
            raise UnknownSourceError(
                message=f"配信元 {source_id} はありません", source_id=source_id
            )
        return matches[0]

    def statuses(self) -> list[SourceStatus]:
        return [
            SourceStatus(id=source.id, index=index, status="serving")
            for index, source in enumerate(self._sources)
        ]


@pytest.fixture
def make_registry() -> Callable[..., FakeRegistry]:
    """配信元の一覧の偽物を作る関数を返す。"""

    def _make(*sources: ServedSource) -> FakeRegistry:
        return FakeRegistry(list(sources))

    return _make


@pytest.fixture
def make_target() -> Callable[..., Target]:
    """読み書きの場所を作る関数を返す。"""

    def _make(source: ServedSource, **overrides: object) -> Target:
        values: dict[str, object] = {
            "source": source,
            "base": source.root,
            "ref": None,
            "worktree": None,
            "access": "write",
        }
        values.update(overrides)
        return cast("Callable[..., Target]", Target)(**values)

    return _make


@pytest.fixture
def make_document() -> Callable[..., Document]:
    """文書を作る関数を返す。"""

    def _make(**overrides: object) -> Document:
        values: dict[str, object] = {
            "id": "doc-1",
            "kind": "rules",
            "source_id": "sample",
            "path": "rules/doc-1.yaml",
            "record_index": None,
            "data": {"id": "doc-1", "name": "文書 1"},
            "body": "id: doc-1\nname: 文書 1\n",
            "body_path": None,
            "metadata": {"id": "doc-1", "name": "文書 1"},
            "version": "9d0e11",
            "created": None,
            "updated": None,
        }
        values.update(overrides)
        return cast("Callable[..., Document]", Document)(**values)

    return _make


FILES_SCHEMA = (
    "title: file\n"
    "type: object\n"
    "properties:\n"
    "  files:\n"
    "    type: array\n"
    "    items:\n"
    "      type: object\n"
)

SOURCE_CONFIG_TEMPLATE = (
    "name: {name}\n"
    "{version}"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
)

FILES_ROW = (
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


@pytest.fixture
def make_source_dir(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> Callable[..., Path]:
    """検証を通る配信元のフォルダを作り、`project-index.yaml` のパスを返す関数を返す。

    `unindexed` は管理用の YAML に無いファイルの数、`version` は設定の `version`。
    """

    def _make(name: str, *, unindexed: int = 0, version: str | None = None) -> Path:
        root = tmp_path / name
        version_line = "" if version is None else f'version: "{version}"\n'
        config = SOURCE_CONFIG_TEMPLATE.format(name=name, version=version_line)
        files = {
            "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
        }
        if unindexed:
            config += FILES_ROW
            files["schemas/files.schema.yaml"] = FILES_SCHEMA
            files["src/files.yaml"] = "files:\n  - path: a.py\n"
            files["src/a.py"] = "a = 1\n"
            files.update({f"src/u{index}.py": "x = 1\n" for index in range(unindexed)})
        files["project-index.yaml"] = config
        write_files(root, files)
        return root / "project-index.yaml"

    return _make


@pytest.fixture
def write_settings(tmp_path: Path) -> Callable[..., Path]:
    """端末の設定をファイルに書き、そのパスを返す関数を返す（JSON は YAML として解析できる）。"""

    def _write(sources: list[YamlObject], **top: object) -> Path:
        values: dict[str, object] = {
            "version": "1",
            "clone": str(tmp_path / "clone"),
            "state_dir": str(tmp_path / "state"),
            "sources": sources,
        }
        values.update(top)
        path = tmp_path / "settings.yaml"
        path.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
        return path

    return _write


@pytest.fixture
def make_real_handlers() -> Callable[[Path], Handlers]:
    """端末の設定のファイルを読み、部品を本物で配線した配線済みの関数を作る関数を返す。"""

    def _make(settings_path: Path) -> Handlers:
        terminal = load_terminal_config(settings_path, settings=load_settings())
        handlers = build_handlers(terminal, load_settings())
        handlers.reload_sources(terminal)
        return handlers

    return _make


@pytest.fixture
def migrations_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """移し替えの手順の配置先を一時のフォルダに差し替え、そのフォルダを返す。

    絶対パスを手順のフォルダの名前に差し替えると、パッケージのフォルダにつないでも絶対パスが残る。
    """
    root = tmp_path / "migrations"
    root.mkdir()
    monkeypatch.setattr("project_index.features.migrate.types.MIGRATIONS_DIR", str(root))
    monkeypatch.setattr(
        "project_index.features.migrate.steps.MIGRATIONS_DIR", str(root), raising=False
    )
    return root


@pytest.fixture
def write_steps(migrations_root: Path) -> Callable[..., None]:
    """移し替えの手順のファイル（`{kind}/{バージョン}/steps.yaml`）を書く関数を返す。"""

    def _write(kind: str, version: str, steps: list[YamlObject]) -> None:
        target = migrations_root / kind / version / "steps.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")

    return _write


@pytest.fixture
def settings_version_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """project-index が参照できる端末の設定のバージョンを `2` に差し替える。"""
    monkeypatch.setattr("project_index.features.settings.query.SETTINGS_VERSION", "2")
    for target in (
        "project_index.features.migrate.service.SETTINGS_VERSION",
        "project_index.features.admin.service.SETTINGS_VERSION",
        "project_index.main.SETTINGS_VERSION",
        "project_index.commands.SETTINGS_VERSION",
    ):
        monkeypatch.setattr(target, "2", raising=False)


ALIAS_CONFIG = (
    "name: {name}\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "  - id: terms\n"
    "    paths: [docs/term/*.yaml]\n"
    "    schema: schemas/term.schema.yaml\n"
    "    alias_type: term\n"
    "  - id: refs\n"
    "    paths: [docs/ref/*.yaml]\n"
    "    schema: schemas/term.schema.yaml\n"
    "    alias_type: doc\n"
)

TERM_SCHEMA = "title: term\ntype: object\n"

# どの文書にも当たらない `auto` の条件のタブ `none` を持つ nav
NONE_NAV = (
    "nav:\n"
    "  tabs:\n"
    "    - title: 規約\n"
    "      items:\n"
    "        - auto: {document: rules}\n"
    "    - title: none\n"
    "      items:\n"
    "        - auto: {filter: {field: tags, op: eq, values: [none]}}\n"
)


@pytest.fixture
def make_alias_source_dir(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> Callable[..., Path]:
    """`alias_type` の行を持つ配信元のフォルダを作り、`project-index.yaml` のパスを返す関数を返す。

    用語「作業範囲」と文書の別名「設定のリファレンス」を置く。`broken` は `aliases` が `3` の用語「壊れた用語」を置くか、`none_nav` はどの文書にも当たらない条件のタブ `none` を持つ `nav` を置くか。
    """

    def _make(name: str = "sample", *, broken: bool = False, none_nav: bool = False) -> Path:
        root = tmp_path / name
        files = {
            "project-index.yaml": ALIAS_CONFIG.format(name=name) + (NONE_NAV if none_nav else ""),
            "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
            "schemas/term.schema.yaml": TERM_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
            "docs/term/scope.yaml": (
                "id: scope\n"
                "name: 作業範囲\n"
                "description: 触ってよい範囲\n"
                "aliases: [scope, 担当範囲]\n"
                "avoid: [担当領域]\n"
            ),
            "docs/ref/settings.yaml": (
                "id: settings\n"
                "name: 設定のリファレンス\n"
                "description: 設定のキーの一覧\n"
                "aliases: [settings]\n"
            ),
        }
        if broken:
            files["docs/term/broken.yaml"] = (
                "id: broken\nname: 壊れた用語\ndescription: 型の違う別名\naliases: 3\n"
            )
        write_files(root, files)
        return root / "project-index.yaml"

    return _make


REPO_ROOT = Path(__file__).parents[3]

RECORDS_NAV_CONFIG = (
    "name: sample\n"
    "documents:\n"
    "  - id: notes\n"
    "    paths: [notes/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def records_files_schema(field: str, field_type: str) -> str:
    """`templates/files.schema.yaml` の 1 行の項目に `field`（型 `field_type`）を追加したスキーマを返す。"""
    schema = load_roundtrip(
        (REPO_ROOT / "templates" / "files.schema.yaml").read_text(encoding="utf-8")
    )
    schema["properties"]["files"]["items"]["properties"][field] = {"type": field_type}
    return dump_roundtrip(schema)


@pytest.fixture
def make_records_nav_source_dir(
    tmp_path: Path, write_files: Callable[[Path, dict[str, str]], None]
) -> Callable[..., Path]:
    """1 行に項目を追加した `records: files` の行 `notes` の配信元のフォルダを作り、`project-index.yaml` のパスを返す関数を返す。

    `values` はファイル名（拡張子 `.md`）→ 項目 `field` の値、`nav_filter` はあれば行 `notes` をその条件で絞るタブ `notes` を持つ `nav` を置く。
    `metadata` はあれば行 `notes` の `metadata`（共通のキー → 列名）にする。
    """

    def _make(
        field: str,
        field_type: str,
        values: YamlObject,
        *,
        nav_filter: YamlObject | None = None,
        metadata: dict[str, str] | None = None,
    ) -> Path:
        root = tmp_path / "sample"
        rows = "".join(
            f"  - path: {stem}.md\n    {field}: {value}\n" for stem, value in values.items()
        )
        config = RECORDS_NAV_CONFIG
        # metadata の指定あり: 行 notes の末尾に metadata のキーを足す
        if metadata is not None:
            config += f"    metadata: {json.dumps(metadata)}\n"
        if nav_filter is not None:
            auto = json.dumps({"document": "notes", "filter": nav_filter})
            config += f"nav:\n  tabs:\n    - title: notes\n      items:\n        - auto: {auto}\n"
        files = {
            "project-index.yaml": config,
            "schemas/files.schema.yaml": records_files_schema(field, field_type),
            "notes/files.yaml": "files:\n" + rows,
            **{f"notes/{stem}.md": f"# {stem}\n" for stem in values},
        }
        write_files(root, files)
        return root / "project-index.yaml"

    return _make


def _no_reload(terminal: object) -> list[object]:
    """配信元を再読み込みしない偽物。"""
    return []


NOTES_DB_ROWS = [
    ("n1", "ゲーム実況 1", "今日の目標 1", '["game"]', '["実況"]'),
    ("n2", "雑談 1", "今日の目標 2", '["talk"]', "[]"),
]


@pytest.fixture
def make_notes_db() -> Callable[..., Path]:
    """配信元のフォルダの `data/notes.db` に表 `notes`（`n1`・`n2`）を作る関数を返す。"""

    def _make(root: Path, rows: list[tuple[str, str, str, str, str]] | None = None) -> Path:
        path = root / "data" / "notes.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE notes (id TEXT, title TEXT, summary TEXT, tags TEXT, aliases TEXT)"
        )
        conn.executemany(
            "INSERT INTO notes VALUES (?, ?, ?, ?, ?)", NOTES_DB_ROWS if rows is None else rows
        )
        conn.commit()
        conn.close()
        return path

    return _make


def notes_db_table(**sqlite_overrides: object) -> DocumentTable:
    """`data/notes.db` の表 `notes` を指す行 `notes_db` を返す。"""
    from project_index.features.sources.types import SqliteColumn, SqliteTable

    values: dict[str, object] = {
        "file": "data/notes.db",
        "table": "notes",
        "columns": [
            SqliteColumn(name="id", description="ID"),
            SqliteColumn(name="title", description="タイトル"),
            SqliteColumn(name="summary", description="要約"),
            SqliteColumn(name="tags", type="json", description="タグ"),
            SqliteColumn(name="aliases", type="json", description="別名"),
        ],
    }
    values.update(sqlite_overrides)
    table_id = str(values.pop("table_id", "notes_db"))
    return DocumentTable(
        id=table_id,
        paths=[],
        schema_path=None,
        sqlite=cast("Callable[..., SqliteTable]", SqliteTable)(**values),
        metadata={"name": "title", "description": "summary"},
    )


NOTES_DB_CONFIG_ROW = (
    "  - id: notes_db\n"
    "    sqlite:\n"
    "      file: data/notes.db\n"
    "      table: notes\n"
    "      columns:\n"
    "        - {name: id, description: ID}\n"
    "        - {name: title, description: タイトル}\n"
    "        - {name: summary, description: 要約}\n"
    "        - {name: tags, type: json, description: タグ}\n"
    "        - {name: aliases, type: json, description: 別名}\n"
    "    metadata: {name: title, description: summary}\n"
)


SQLITE_SOURCE_CONFIG = (
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    + NOTES_DB_CONFIG_ROW.replace("      table: notes\n", "      table: notes\n      limit: 1\n")
    + "  - id: missing_db\n"
    "    sqlite:\n"
    "      file: data/missing.db\n"
    "      table: notes\n"
    "      columns:\n"
    "        - {name: id, description: ID}\n"
)


@pytest.fixture
def make_sqlite_source_dir(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_notes_db: Callable[..., Path],
) -> Callable[..., Path]:
    """YAML の行 `rules`・`limit: 1` の行 `notes_db`（2 行）・ファイルの無い行 `missing_db` を持つ配信元を作り、`project-index.yaml` のパスを返す関数を返す。"""

    def _make(name: str = "sample") -> Path:
        root = tmp_path / name
        write_files(
            root,
            {
                "project-index.yaml": f"name: {name}\n" + SQLITE_SOURCE_CONFIG,
                "schemas/rule.schema.yaml": SAMPLE_SCHEMA,
                "docs/rule/doc-1.yaml": "id: doc-1\nname: 文書 1\n",
            },
        )
        make_notes_db(root)
        return root / "project-index.yaml"

    return _make


@pytest.fixture
def make_view_env(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_registry: Callable[..., FakeRegistry],
    make_handlers: Callable[..., Handlers],
) -> Callable[..., SimpleNamespace]:
    """文書を置いた配信元 sample と、実物の部品をまとめた配線済みの関数を作る関数を返す。

    返す値は handlers（配線済みの関数）・source（配信元）・root（配信元のフォルダ）を持つ。
    """

    def _make(
        files: dict[str, str] | None = None,
        *,
        root: Path | None = None,
        converters: list[ScriptEntry] | None = None,
        converter_timeout: float = 10,
        tables: list[DocumentTable] | None = None,
        nav: YamlObject | None = None,
        extra_sources: list[ServedSource] | None = None,
        decision_folders: list[str] | None = None,
        diff_ignore_keys: list[str] | None = None,
        direct_commit: DirectCommitConfig | None = None,
        **source_overrides: object,
    ) -> SimpleNamespace:
        if root is None:
            root = tmp_path / "sample"
            default_files = {"docs/a.yaml": "id: a\nname: A\n", "docs/b.yaml": "id: b\nname: B\n"}
            write_files(root, files or default_files)
        row = DocumentTable(
            id="rules",
            paths=["docs/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            converter="c" if converters else None,
        )
        config = make_source_config(
            documents=tables or [row],
            converters=converters or [],
            nav=nav,
            decision_folders=decision_folders or [],
            direct_commit=direct_commit,
            **({} if diff_ignore_keys is None else {"diff_ignore_keys": diff_ignore_keys}),
        )
        source = make_served_source(id="sample", root=root, config=config, **source_overrides)
        store = DocumentStore(SnapshotStore(tmp_path / "snapshots"))
        handlers = make_handlers(
            registry=make_registry(source, *(extra_sources or [])),
            store=store,
            snapshots=store.snapshots,
            converter=ConvertService(tmp_path / "converted", store, converter_timeout),
        )
        return SimpleNamespace(handlers=handlers, source=source, root=root)

    return _make
