"""読み取り API の型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_serializer

from project_index.features.search.types import Condition, Group
from project_index.features.sources.schema_ref import SchemaRef
from project_index.features.sources.types import DocumentTable, SourceConfig
from project_index.shared.api_model import ApiModel
from project_index.shared.json_types import YamlObject


class NavItem(ApiModel):
    """サイドバーの見出しか文書の 1 行。"""

    kind: Literal["group", "page"]
    title: str
    path: str | None = None
    items: list[NavItem] = Field(default_factory=lambda: list[NavItem]())


class NavTab(ApiModel):
    """上のタブ 1 つとそのサイドバー。"""

    title: str
    items: list[NavItem]


class ConversionError(ApiModel):
    """文書の取得の `conversionError`（変換の失敗と同じフィールド）。"""

    reason: Literal["timeout", "exit", "not_runnable", "invalid_yaml"]
    kind: str
    script: str | None = None
    detail: str
    file: str | None = None
    line: int | None = None
    column: int | None = None


class GitHubTarget(ApiModel):
    """配信元の設定の `github`（起票先）。"""

    repository: str
    issue_labels: list[str]


class SearchItem(ApiModel):
    """語での検索の結果の文書。"""

    path: str
    id: str
    file_path: str
    name: str
    snippets: list[str]
    # 本文のうち snippets と同じ条件に該当した行の数（snippets の上限に関わらず全ての行を数える）
    match_count: int
    # `include_excluded` で返却した `search_exclude` に該当する文書だけ `True`
    excluded: bool = False


class SearchResult(ApiModel):
    """GET `/sources/{source}/search` の応答。"""

    total_count: int
    items: list[SearchItem]
    # `search_exclude` に該当して除いた文書の件数
    excluded_count: int = 0


class RefItem(ApiModel):
    """ブランチかタグ 1 つ。"""

    name: str
    commit: str


class CommitItem(ApiModel):
    """最近の commit 1 件。"""

    commit: str
    date: str
    subject: str


class RefsResponse(ApiModel):
    """GET `/sources/{source}/refs` の応答。"""

    git: bool
    default_ref: str
    branches: list[RefItem] = Field(default_factory=list[RefItem])
    tags: list[RefItem] = Field(default_factory=list[RefItem])
    commits: list[CommitItem] = Field(default_factory=list[CommitItem])


class SourceConfigDirectCommit(ApiModel):
    """配信元の設定の取得の `directCommit`（配信元の設定の `direct_commit` のうち画面のサーバーが使用する値）。"""

    # 本文の直コミットを断り、メタデータだけを許可する種類。作業場所と端末の設定では絞らない
    metadata_only_kinds: list[str] = Field(default_factory=list[str])


class SourceNavAuto(BaseModel):
    """配信元の設定の `nav` の項目の `auto`。"""

    document: str | None = None
    # 項目のパスか、フォルダでグループ化する `@folder`
    group_by: str | None = None
    # `@folder` で作る group の入れ子の階層数の上限。1 以上の整数かは配信元の設定のスキーマが検証する
    folder_depth: int | None = None
    filter: Condition | Group | None = None


class SourceNavItem(BaseModel):
    """配信元の設定の `nav.tabs[].items[]`（入れ子を含む）の 1 件。"""

    # 画面が参照する `group`・`page`・`title` などの追加のキーは値のまま持つ
    model_config = ConfigDict(extra="allow")

    items: list[SourceNavItem] | None = None
    auto: SourceNavAuto | None = None


class SourceNavTab(BaseModel):
    """配信元の設定の `nav.tabs[]` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    title: str
    items: list[SourceNavItem]


class SourceNav(BaseModel):
    """配信元の設定の `nav`。キーは配信元の設定のまま snake_case にする。"""

    model_config = ConfigDict(extra="forbid")

    tabs: list[SourceNavTab] = Field(default=[])


class SourceDocumentRow(DocumentTable):
    """配信元の設定の取得の `documents[]` の 1 件。キーは配信元の設定のまま snake_case にする。"""

    model_config = ConfigDict(serialize_by_alias=True)

    schema_path: str | SchemaRef | None = Field(
        default=None, validation_alias="schema", serialization_alias="schema"
    )

    @classmethod
    def from_domain(cls, row: DocumentTable) -> Self:
        """配信元の設定の文書の行を、既定値を埋めた応答の行にする。"""
        return cls.model_validate(row.model_dump())


class SourceDiff(BaseModel):
    """配信元の設定の取得の `diff`。"""

    ignore_keys: list[str] = Field(default=SourceConfig.model_fields["diff_ignore_keys"].default)


class SourceDecisions(BaseModel):
    """配信元の設定の取得の `decisions`。"""

    folders: list[str] = Field(default=SourceConfig.model_fields["decision_folders"].default)


class SourceConfigResponse(ApiModel):
    """GET `/sources/{source}/config` の応答。"""

    nav: SourceNav | None
    documents: list[SourceDocumentRow]
    decisions: SourceDecisions
    github: GitHubTarget | None
    diff: SourceDiff
    direct_commit: SourceConfigDirectCommit
    schemas: dict[str, YamlObject] | None = None

    @field_serializer("nav")
    def serialize_nav(self, nav: SourceNav | None) -> dict[str, JsonValue] | None:
        """`nav` を配信元の設定に記載したキーだけの辞書にする。"""
        if nav is None:
            return None
        return nav.model_dump(by_alias=True, mode="json", exclude_unset=True)


class DocumentCommonKeys(BaseModel):
    """文書の一覧・文書の取得の `common_keys`。キーは `METADATA_KEYS` の名前のまま snake_case にする。"""

    id: str | None = None
    name: str | None = None
    description: str | None = None
    # 文字列か `name` を持つオブジェクトの並び
    tags: list[JsonValue] | None = None
    main_tags: list[JsonValue] | None = None
    # `to`・`type` を持つオブジェクトの並び
    related: list[JsonValue] | None = None
    status: str | None = None
    alias_type: str | None = None
    aliases: list[JsonValue] | None = None
    command: str | None = None
    cwd: str | None = None
    url: str | None = None
    avoid: list[JsonValue] | None = None
    skill: str | None = None
    tool: str | None = None
    path: str | None = None
    port: int | None = None
    replacement: str | None = None
    visibility: str | None = None


class DocumentListItem(ApiModel):
    """文書の一覧の 1 件と、文書の取得のメタデータ。"""

    id: str
    path: str
    kind: str
    # 配信中の配信元の設定の、文書の種類の行の `title`（行が持たなければ `None`）
    kind_title: str | None = None
    name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=list[str])
    visibility: str | None = None
    body_path: str | None = None
    common_keys: DocumentCommonKeys | None = None

    @field_serializer("common_keys")
    def serialize_common_keys(
        self, common_keys: DocumentCommonKeys | None
    ) -> dict[str, JsonValue] | None:
        """`common_keys` を文書に有るキーだけの辞書にする。"""
        if common_keys is None:
            return None
        return common_keys.model_dump(mode="json", exclude_unset=True)


class DocumentListEntry(DocumentListItem):
    """文書の一覧の 1 件。文書の取得のメタデータに無いバージョンと値を持つ。"""

    version: str
    value: YamlObject | None = None
    # 文書の行の `search_exclude` に該当するか
    excluded: bool = False


class DocumentListResponse(ApiModel):
    """GET `/sources/{source}/docs` の応答。"""

    ref: str
    documents: list[DocumentListEntry]


class DocumentValueResponse(ApiModel):
    """GET `/sources/{source}/docs/{path}` の応答。"""

    source: str
    ref: str
    path: str
    value: YamlObject | None
    # `schema` は BaseModel の属性と重なるため、Python の名前を変えて JSON のキーだけ `schema` にする
    schema_: YamlObject | None = Field(alias="schema")
    metadata: DocumentListItem | None
    body: str | None = None
    body_path: str | None = None
    # 1 ファイル 1 文書の行の YAML の文書のファイルの内容（`replace` の `content` にそのまま指定できる）
    content: str | None = None
    markdown: str | None = None
    conversion_error: ConversionError | None = None
    updated_at: datetime
    # `value` の最上位のキー → 値のハッシュ。書き込みの `expected_version` の辞書に指定して照合する
    item_versions: dict[str, str] = Field(default_factory=dict[str, str])


class DecisionItem(ApiModel):
    """検討事項の ID の一覧の 1 件。"""

    id: str
    folders: int


class DecisionListResponse(ApiModel):
    """GET `/sources/{source}/decisions` の応答。"""

    decisions: list[DecisionItem]


class DecisionResponse(ApiModel):
    """GET `/sources/{source}/decisions/{id}` の応答。"""

    id: str
    folder: str
    body: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NavAutoCount:
    """`nav` の `auto` 1 つと、その条件に当たる文書の数。"""

    path: str
    tab: str
    filter: YamlObject | None
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RawFile:
    """ファイルの中身の取得の結果（バイト列と `Content-Type`）。"""

    content: bytes
    media_type: str
