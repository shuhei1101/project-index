"""管理の MCP の `status`・`reload`・`check_project`・`try_convert`・`write_nav` の要求と結果の型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from project_index.features.read.types import NavAutoCount
from project_index.features.settings.types import SourceStatusKind, StorageType
from project_index.features.sources.types import ServedSource
from project_index.shared.errors import Violation
from project_index.shared.json_types import YamlObject
from project_index.shared.runtime import RunningRequest

if TYPE_CHECKING:
    from typing import Self

    from project_index.features.documents.types import SyncReport
    from project_index.features.settings.types import ExcludedRow

# `check_project` が返す同期のずれの内訳の件数
SYNC_ITEMS_LIMIT = 50

# 設定の `version` と project-index が参照できるバージョンの比較
type VersionState = Literal["current", "old", "newer"]


@dataclass(frozen=True)
class SyncCounts:
    """文書のストアの『メタデータのずれ』の 7 つの並びの件数。"""

    missing_refs: int
    unindexed_files: int
    missing_body_files: int
    unresolved_related: int
    duplicate_files: int = 0
    duplicate_ids: int = 0
    mismatched_common_keys: int = 0

    @classmethod
    def of(cls, report: SyncReport) -> Self:
        """`SyncReport` から作る。"""
        return cls(
            missing_refs=len(report.missing_refs),
            unindexed_files=len(report.unindexed_files),
            missing_body_files=len(report.missing_body_files),
            unresolved_related=len(report.unresolved_related),
            duplicate_files=len(report.duplicate_files),
            duplicate_ids=len(report.duplicate_ids),
            mismatched_common_keys=len(report.mismatched_common_keys),
        )


@dataclass(frozen=True)
class SyncItem:
    """同期のずれ 1 件の種類と値。"""

    kind: Literal[
        "missing_refs",
        "unindexed_files",
        "missing_body_files",
        "unresolved_related",
        "duplicate_files",
        "duplicate_ids",
        "mismatched_common_keys",
    ]
    path: str


@dataclass(frozen=True)
class ExcludedRowItem:
    """`status`・`check_project` が返却する、行に閉じる違反で配信から除外する `documents[]` の行。"""

    # `documents[]` の行の番号（0 始まり）
    index: int
    kind: str
    # `{キーのパス}: {理由}`
    errors: list[str]

    @classmethod
    def of(cls, row: ExcludedRow) -> Self:
        """配信元の除外した行から作る。"""
        return cls(index=row.index, kind=row.kind, errors=list(row.errors))


@dataclass(frozen=True)
class SourceState:
    """`status` と `reload` が返す配信元 1 つの状態。"""

    id: str
    status: SourceStatusKind
    errors: list[str]
    config_version: str | None
    version_state: VersionState | None
    sync: SyncCounts | None
    # `serving` のとき、行に閉じる違反で配信から除外した行
    excluded_rows: list[ExcludedRowItem] = field(default_factory=list[ExcludedRowItem])
    # 自動の再試行を待っているときの、最後の失敗の理由
    retry_reason: str | None = None


@dataclass(frozen=True)
class TerminalState:
    """読んだ端末の設定のパスとバージョンの新旧。"""

    file: str
    version_state: VersionState


@dataclass(frozen=True)
class ServerStatus:
    """`status` の結果。"""

    address: str
    version: str
    pid: int
    terminal: TerminalState
    sources: list[SourceState]
    # 配信元の初回の読み込みが終わっていないとき True（その間は sources が空）
    loading: bool = False
    # 配信元の裏の検査（起動の後・reload・端末の設定の保存の後）が済んでいないとき True
    checking: bool = False
    # 裏のリビジョンの書き出しが済んでいないとき True
    exporting: bool = False
    # 文書の MCP・読み取り API・書き込みの後の通知の判定の終わっていない要求（経過秒の長い順）
    running: list[RunningRequest] = field(default_factory=list[RunningRequest])
    # 動いているプロセスが起動した時点の端末の設定の clone の HEAD（読めなかったときは None）
    commit: str | None = None


@dataclass(frozen=True)
class NotServedItem:
    """検証に失敗した配信元の ID と理由。"""

    id: str
    errors: list[str]


@dataclass(frozen=True)
class ReloadResult:
    """`reload` の結果。"""

    added: list[str]
    removed: list[str]
    not_served: list[NotServedItem]
    sources: list[SourceState]


@dataclass(frozen=True)
class ScriptErrorItem:
    """実行できないスクリプト 1 つ。"""

    script: str
    reason: str


class CheckProjectRequest(BaseModel):
    """`check_project` の引数。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        description="配信元のフォルダか、配信元の設定のファイル（`project-index.yaml`・`project-index.local.yaml` など）の絶対パス"
    )
    config: str | None = Field(
        default=None,
        description="ファイルに記載する前の `project-index.yaml` の中身（YAML の文字列）。省くとファイルを読み込む",
    )
    format: Literal["markdown", "json"] = Field(default="markdown", description="返却する形式")
    storage_type: StorageType | None = Field(
        default=None,
        description="配信元の読み書きの方法。`disk` は Git を参照せずに検査する。省くと、配信元のフォルダが Git の作業ツリーの中なら `git`、外なら `disk`",
    )


@dataclass(frozen=True)
class CheckSync(SyncCounts):
    """同期の件数と、先頭 `SYNC_ITEMS_LIMIT` 件までの内訳。"""

    items: list[SyncItem] = field(default_factory=list[SyncItem])


@dataclass(frozen=True)
class CheckProjectResult:
    """`check_project` の結果。"""

    path: str
    registered_id: str | None
    config_version: str | None
    version_state: VersionState | None
    violations: list[Violation]
    missing_paths: list[str]
    script_errors: list[ScriptErrorItem]
    sync: CheckSync | None
    warnings: list[Violation] = field(default_factory=list[Violation])
    alias_schema_version: str = ""
    # 起動・`reload` で配信から除外する行。配信元に及ぶ違反があれば空
    excluded_rows: list[ExcludedRowItem] = field(default_factory=list[ExcludedRowItem])


class TryConvertRequest(BaseModel):
    """`try_convert` の引数。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="配信元のフォルダか `project-index.yaml` の絶対パス")
    file: str = Field(description="変換するファイルの、配信元からの相対パス")
    config: str | None = Field(
        default=None,
        description="ファイルに記載する前の `project-index.yaml` の中身（YAML の文字列）。省くとファイルを読み込む",
    )


@dataclass(frozen=True)
class TryConvertResult:
    """`try_convert` の結果。"""

    kind: str
    converter: str
    markdown: str


@dataclass(frozen=True)
class CandidateSource:
    """端末の設定によらずパスから読んだ配信元と、読んだときの違反。"""

    root: Path
    config_version: str | None
    violations: list[Violation]
    script_violations: list[Violation]
    source: ServedSource | None


class FormatRequest(BaseModel):
    """`status`・`reload` の引数。"""

    model_config = ConfigDict(extra="forbid")

    format: Literal["markdown", "json"] = Field(default="markdown", description="返却する形式")


class NavOperation(BaseModel):
    """`write_nav` の `operations` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    op: Literal["add", "update", "remove"] = Field(description="追加・修正・削除")
    tab: str = Field(description="対象のタブの名前（`nav.tabs[].title`）")
    item: str | None = Field(
        default=None,
        description="タブの中の `group` の名前。入れ子は ` > ` で区切る。省くとタブそのもの",
    )
    value: YamlObject | None = Field(
        default=None,
        description="タブか項目の中身（`nav` と同じ書式）。`add`・`update` で必須",
    )


class WriteNavRequest(BaseModel):
    """`write_nav` の引数。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="配信元のフォルダか `project-index.yaml` の絶対パス")
    operations: list[NavOperation] = Field(description="並べた順に適用する操作（1 件以上）")
    format: Literal["markdown", "json"] = Field(default="markdown", description="返却する形式")


@dataclass(frozen=True)
class WriteNavResult:
    """書いた `nav` と条件ごとの文書の数・警告。"""

    path: str
    nav: str
    counts: list[NavAutoCount]
    warnings: list[Violation]
