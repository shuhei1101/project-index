"""説明の要求と結果の型。"""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from project_index.features.access.types import CWD_DESCRIPTION, WORKTREE_DESCRIPTION, Workplace
from project_index.features.history.types import WorktreeInfo
from project_index.features.search.fields import FieldType
from project_index.shared.json_types import YamlObject
from project_index.shared.source_access import SourceAccess

# 引数なしの一覧に添える注意の量
type WarningsMode = Literal["summary", "full", "none"]


class DescribeRequest(BaseModel):
    """`describe` の引数。"""

    model_config = ConfigDict(extra="forbid")

    source: str | None = None
    kind: str | None = None
    worktree: str | None = Field(default=None, description=WORKTREE_DESCRIPTION)
    format: Literal["markdown", "json"] = "markdown"
    cwd: str | None = Field(default=None, description=CWD_DESCRIPTION)
    outside_scope: bool = Field(
        default=False,
        description=(
            "true のとき、scope に該当しない配信元を outside_read が真なら"
            "作業範囲の外（参考）として参照する（source が ID 1 つのとき）。"
            "source を省くと、使用できる配信元の一覧に作業範囲の外で参照できる配信元の一覧を加える"
        ),
    )
    warnings: WarningsMode = Field(
        default="summary",
        description=(
            "source を省いた一覧に添える注意の量。既定の summary は作業中の配信元の注意のみを"
            "配信元ごとに 1 行へまとめる。1 件ごとの詳細とほかの配信元の注意は full、"
            "none は注意を出さない"
        ),
    )


@dataclass(frozen=True)
class KindSummary:
    """種類の一覧の 1 行。"""

    id: str
    description: str
    # `documents[].sqlite` を持つ行（読み取り専用）の種類か
    sqlite: bool = False


@dataclass(frozen=True)
class OutsideSource:
    """作業範囲の外で参照できる配信元の一覧の 1 行。"""

    id: str
    description: str
    when: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class SourceListResult:
    """引数なしの結果。"""

    workplace: Workplace
    sources: list[SourceAccess]
    # `outside_scope` を渡したときだけ持つ（0 件は空のリスト）
    outside_sources: list[OutsideSource] | None = None
    warnings: list[str] = field(default_factory=list[str])
    # `summary` で注意を省いたかまとめたときの案内（`None` は json でキーを落とす）
    warnings_note: str | None = None
    # `summary` で注意を省いた作業中でない配信元の数（0 件は `None`）
    warnings_omitted_sources: int | None = None


@dataclass(frozen=True)
class CollectedWarnings:
    """引数なしの一覧に添える注意と案内。"""

    warnings: list[str] = field(default_factory=list[str])
    # `summary` で注意を省いたかまとめたときの案内の文
    note: str | None = None
    # `summary` で注意を省いた作業中でない配信元の数（0 件と `summary` 以外は `None`）
    omitted_sources: int | None = None


@dataclass(frozen=True)
class DirectCommitGuide:
    """`describe(source)` の `direct_commit`。"""

    branch: str
    branches: list[str]
    # 今の作業場所から直コミットできる種類
    kinds: list[str]
    # `kinds` のうち、本文の直コミットを断り、メタデータだけを許可する種類
    metadata_only_kinds: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class SourceGuideResult:
    """`source` だけの結果。"""

    source_id: str
    instructions: str
    kinds: list[KindSummary]
    outside_scope: bool = False
    when: list[str] = field(default_factory=list[str])
    refs: dict[str, list[str]] | None = None
    worktrees: list[WorktreeInfo] | None = None
    # 今の作業場所から直コミットできる種類が 1 つ以上あるときだけ
    direct_commit: DirectCommitGuide | None = None
    # 行に閉じる違反で除外した行ごとの警告（引数なしの警告と同じ文）
    warnings: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class JsonField:
    """`search_docs` の項目に指定できる JSON 列内のキー 1 件。"""

    # 列名から始まるパス（`actions[].issue.number`）
    name: str
    type: FieldType


@dataclass(frozen=True)
class JsonColumnGuide:
    """構造を宣言した JSON 列の、宣言と列内のキー。"""

    # `sqlite.columns[].json.schema` の値そのまま
    schema: YamlObject
    fields: list[JsonField]


@dataclass(frozen=True)
class ColumnGuide:
    """SQLite の表の行の種類の `columns[]` の 1 要素。"""

    name: str
    type: Literal["text", "integer", "real", "json"]
    description: str
    # 構造を宣言した JSON 列のみが持つ
    json: JsonColumnGuide | None = None


@dataclass(frozen=True)
class KindSchemaResult:
    """`source`・`kind` の結果。"""

    source_id: str
    kind: str
    schema_text: str
    schema: YamlObject
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    outside_scope: bool = False
    # `sqlite` を持つ行の列の説明（`schema_text` は空、`schema` は列の説明のスキーマ）
    columns: list[ColumnGuide] | None = None
