"""配信元の設定と配信中の配信元の型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field, model_validator

from project_index.features.sources.schema_ref import SchemaRef
from project_index.shared.errors import KindNotServedError, UnknownKindError, Violation
from project_index.shared.json_types import YamlObject
from project_index.shared.narrowing import is_dict, is_list

if TYPE_CHECKING:
    # settings.types が sources.types を import するため、型の注釈だけで参照する
    from project_index.features.settings.types import OnConflictScript  # noqa: TC004

SOURCE_CONFIG_VERSION = "3"

type SourceStatusKind = Literal["serving", "not_served", "disabled", "loading"]

# 配信元の読み書きの方法（`git` は default_ref から参照、`disk` は登録したフォルダのファイルを参照する）
type StorageType = Literal["git", "disk"]


# `documents[].sqlite.limit` を省いた行が読み込む行の上限
SQLITE_ROW_LIMIT = 1000


class SqliteColumn(BaseModel):
    """`documents[].sqlite.columns[]` の 1 要素。"""

    model_config = ConfigDict(frozen=True)

    name: str
    # `json` は JSON の文字列を配列・オブジェクトにして持つ
    type: Literal["text", "integer", "real", "json"] = "text"
    description: str


class SqliteTable(BaseModel):
    """`documents[].sqlite` の値。"""

    model_config = ConfigDict(frozen=True)

    # 配信元のフォルダからの相対パス
    file: str
    table: str
    where: str | None = None
    # `None` は `id` に対応する列の昇順
    order_by: str | None = None
    limit: int = SQLITE_ROW_LIMIT
    columns: list[SqliteColumn]


class DocumentTable(BaseModel):
    """配信元の設定の `documents[]` の 1 行。"""

    model_config = ConfigDict(frozen=True, validate_by_name=True)

    id: str
    # `sqlite` を持つ行は空
    paths: list[str] = Field(default_factory=list[str])
    # 文字列は配信元の直下からの相対パス、`SchemaRef` はほかの配信元のリビジョンのスキーマ。`sqlite` を持つ行は `None`
    schema_path: str | SchemaRef | None = Field(default=None, validation_alias="schema")
    title: str | None = None
    enabled: bool = True
    validators: list[str] = Field(default_factory=list[str])
    converter: str | None = None
    writable: bool | None = None
    after_write: list[str] = Field(default_factory=list[str])
    search: bool = True
    records: str | None = None
    body_file: str | None = None
    # 偽なら Git 管理外の配信元でも、この行の文書を書き換えるときに `created`・`updated` を付けない
    write_dates: bool = True
    metadata: dict[str, str] = Field(default_factory=dict[str, str])
    exclude: list[str] = Field(default_factory=list[str])
    alias_type: str | None = None
    # `search_docs` の `filter` と同じ構造の、既定の検索から除く文書の条件（読み込んだ辞書のまま）
    search_exclude: YamlObject | None = None
    # SQLite の表を指す行（`paths` は空で、文書は表の 1 行 1 件）
    sqlite: SqliteTable | None = None

    @property
    def is_writable(self) -> bool:
        """`write_docs`・`delete_docs` を許すか（SQLite の表の行は許さず、`writable` が無ければ許す）。"""
        if self.sqlite is not None:
            return False
        return True if self.writable is None else self.writable

    def column(self, key: str) -> str:
        """共通のキーを読み書きする列名（`metadata` に無ければキーと同じ名前）。"""
        return self.metadata.get(key, key)

    def excludes(self, path: str) -> bool:
        """`exclude` のどれかに当たるか（`/` を含む値はパス全体、含まない値はファイル名に当てる）。"""
        target = PurePosixPath(path)
        name = PurePosixPath(target.name)
        return any(
            # `/` を含む値: 配信元の直下からのパスで当てる（`docs/pr/**` など）
            target.full_match(pattern)
            if "/" in pattern
            # `/` を含まない値: ファイル名（パスの末尾の要素）で当てる
            else name.full_match(pattern)
            for pattern in self.exclude
        )

    def matches(self, path: str) -> bool:
        """ファイルがこの行の文書になるか（`paths` に当たり、`exclude` に当たらない）。"""
        target = PurePosixPath(path)
        in_paths = any(target.full_match(pattern) for pattern in self.paths)
        return in_paths and not self.excludes(path)


class ScriptEntry(BaseModel):
    """`validators[]`・`converters[]`・`generators[]` の 1 行。"""

    model_config = ConfigDict(frozen=True)

    id: str
    run: list[str]
    on: list[Literal["read", "write", "delete"]] = Field(default_factory=lambda: ["write"])
    # `converters[]` だけが使う。False の行の変換は変換の結果のキャッシュを参照も保存もしない
    cache: bool = True


class DirectCommitConfig(BaseModel):
    """配信元の設定の `direct_commit`。"""

    model_config = ConfigDict(frozen=True)

    branch: str
    # `direct_commit.kinds[]` の文字列の要素とオブジェクトの要素の `id` を、記載の順に並べたもの（`config: true` の配信元は省ける）
    kinds: list[str] = Field(default_factory=list[str])
    # 上書きできるブランチの名前か glob
    branches: list[str] = Field(default_factory=list[str])
    # `kinds` のうち `body: false` の要素の種類（本文の直コミットを断り、メタデータだけを許可する）
    metadata_only_kinds: list[str] = Field(default_factory=list[str])
    # 書き込みの API が配信元の設定（`project-index.yaml`）を直コミットで書き換えることを許可するか
    config: bool = False

    @model_validator(mode="before")
    @classmethod
    def _split_kinds(cls, value: object) -> object:
        """`kinds[]` のオブジェクトの要素を、種類の ID と本文を断る種類に分ける。"""
        if not is_dict(value):
            return value
        items: object = value.get("kinds")
        if not is_list(items):
            return value
        kinds = [str(item["id"]) if is_dict(item) else str(item) for item in items]
        metadata_only = [
            str(item["id"]) for item in items if is_dict(item) and item.get("body") is False
        ]
        existing: object = value.get("metadata_only_kinds", [])
        if is_list(existing):
            metadata_only = [*(str(kind) for kind in existing), *metadata_only]
        return {**value, "kinds": kinds, "metadata_only_kinds": metadata_only}


class SourceConfig(BaseModel):
    """マージして検証を通した配信元の設定。"""

    model_config = ConfigDict(frozen=True, validate_by_name=True)

    name: str
    version: str = SOURCE_CONFIG_VERSION
    enabled: bool = True
    default_ref: str = "develop"
    # `documents[].paths` の基準のフォルダ（設定ファイルのフォルダからの相対パス）。`None` は設定ファイルのフォルダ
    paths_base: str | None = None
    visibility: YamlObject | None = None
    worktrees: list[str] = Field(default_factory=lambda: ["./.claude/worktrees/*"])
    documents: list[DocumentTable] = Field(default_factory=list[DocumentTable])
    validators: list[ScriptEntry] = Field(default_factory=list[ScriptEntry])
    converters: list[ScriptEntry] = Field(default_factory=list[ScriptEntry])
    generators: list[ScriptEntry] = Field(default_factory=list[ScriptEntry])
    nav: YamlObject | None = None
    ids_format: str | None = Field(default=None, validation_alias=AliasPath("ids", "format"))
    related_types: list[str] = Field(
        default_factory=lambda: ["references", "depends_on", "see_also", "implements", "tests"],
        validation_alias=AliasPath("related", "types"),
    )
    diff_ignore_keys: list[str] = Field(
        default_factory=lambda: ["updated"], validation_alias=AliasPath("diff", "ignore_keys")
    )
    github_repository: str | None = Field(
        default=None, validation_alias=AliasPath("github", "repository")
    )
    github_issue_labels: list[str] = Field(
        default_factory=list[str], validation_alias=AliasPath("github", "issue_labels")
    )
    # `decisions.folders`。設計書の `decisions` の検討事項の文書を探す話し合いの記録のフォルダ
    decision_folders: list[str] = Field(
        default_factory=list[str], validation_alias=AliasPath("decisions", "folders")
    )
    description: str = ""
    instructions: str = ""
    # 使う場面（どういうときにこの配信元で検索するか）の行
    when: list[str] = Field(default_factory=list[str])
    # `None` は直コミットを許可しない
    direct_commit: DirectCommitConfig | None = None


@dataclass(frozen=True)
class ServedSource:
    """検証を通した 1 つの配信元と、読み書きに要る解いた値。"""

    id: str
    # `documents[].paths` と返却する文書のパスの基準のフォルダ
    root: Path
    config_files: list[Path]
    config: SourceConfig
    is_git: bool
    repo_root: Path | None
    scope_read: list[str]
    scope_write: list[str]
    worktree_globs: list[str]
    schemas: dict[str, YamlObject]
    main_root: Path | None = None
    config_commit: str | None = None
    outside_read: bool = True
    # `root` から先頭の設定の YAML のフォルダへの相対パス。`paths_base` を省いた配信元は `.`
    config_dir: PurePosixPath = field(default_factory=PurePosixPath)
    # 端末の設定の行の storage.type。disk のときは is_git が偽、worktree_globs が空
    storage: StorageType | None = None
    # 端末の設定の行でなく、クローンのガイドから作った組み込みの配信元か（文書の MCP だけに出す）
    builtin: bool = False
    # 端末の設定の `sources[].direct_commit.scope` を解いた glob
    direct_commit_scope: list[str] = field(default_factory=list[str])
    # 端末の設定の `sources[].direct_commit.kinds` を解いた glob（配信元の `direct_commit.kinds[]` に無い種類は除く）
    direct_commit_kinds: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # 端末の設定の `sources[].direct_commit.write_api_kinds`（配信元の `direct_commit.kinds[]` に無い種類は除く）
    direct_commit_write_api_kinds: list[str] = field(default_factory=list[str])
    # 端末の設定の `sources[].direct_commit.write_api_config` と配信元の `direct_commit.config` が両方とも真か
    direct_commit_write_api_config: bool = False
    # 端末の設定の `sources[].direct_commit.on_conflict`。書き込みの API が衝突してブランチに残した後に実行する
    direct_commit_on_conflict: OnConflictScript | None = None
    # 配信を続け、直コミットだけを断る違反
    direct_commit_problems: list[Violation] = field(default_factory=list[Violation])
    # 行に閉じる違反で `config.documents` から除外した行
    excluded_rows: tuple[ExcludedRow, ...] = ()

    @property
    def config_root(self) -> Path:
        """先頭の設定の YAML のフォルダを返す。"""
        return self.root / self.config_dir

    def config_path(self, relative: str) -> str:
        """設定ファイルのフォルダからの相対パスを、`root` からの相対パスにする。"""
        return (self.config_dir / relative).as_posix()

    def table(self, kind: str) -> DocumentTable:
        """種類から有効な文書の行を引く。"""
        enabled = [row for row in self.config.documents if row.enabled]
        for row in enabled:
            if row.id == kind:
                return row
        for excluded in self.excluded_rows:
            if excluded.kind == kind:
                raise KindNotServedError(
                    message=f"{self.id}: 種類 {kind} は配信から除外しています（{'・'.join(excluded.errors)}）",
                    kind=kind,
                    violations=[
                        Violation(path=path, rule=rule)
                        for path, _, rule in (error.partition(": ") for error in excluded.errors)
                    ],
                    next_steps=["check_project で配信元の設定の違反を確認してください"],
                )
        raise UnknownKindError(
            message=f"{self.id}: 種類 {kind} はありません",
            kinds=[row.id for row in enabled],
            next_steps=["describe(source) で種類の一覧を確認してください"],
        )

    def script(
        self, table: Literal["validators", "converters", "generators"], script_id: str
    ) -> ScriptEntry:
        """検査・変換・生成の行を ID で引く。"""
        for row in getattr(self.config, table):
            if row.id == script_id:
                return row  # type: ignore[no-any-return]
        msg = f"{table}[{script_id}]"
        raise KeyError(msg)


@dataclass(frozen=True)
class SourceStatus:
    """端末の設定の 1 行が配信中か、外したならその理由。"""

    id: str
    index: int
    status: SourceStatusKind
    errors: list[Violation] = field(default_factory=list[Violation])
    config_version: tuple[str, str] | None = None
    config: tuple[str, ...] = ()
    # `serving` のとき、行に閉じる違反で除外した行
    excluded_rows: tuple[ExcludedRow, ...] = ()


@dataclass(frozen=True)
class ExcludedRow:
    """行に閉じる違反で配信から除外した `documents[]` の 1 行。"""

    # `documents[]` の行の番号（0 始まり。除外する前の番号）
    index: int
    # 行の `id`
    kind: str
    # 違反ごとに `{キーのパス}: {理由}`
    errors: tuple[str, ...]
