"""端末の設定の型。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from project_index.shared.api_model import ApiModel
from project_index.shared.errors import ProjectIndexError, Violation
from project_index.shared.settings import LogLevel

type SourceStatusKind = Literal["serving", "not_served", "disabled", "loading"]

# 配信元の読み書きの方法（`git` は default_ref から参照、`disk` は登録したフォルダのファイルを参照する）
type StorageType = Literal["git", "disk"]

# 端末の設定の 1 行が指す配信元の ID を返す（決定できなければ `None`）
type SourceIdOf = Callable[[SourceEntry], str | None]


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
    # 自動の再試行の対象になっているときの、最後の一時的な失敗の理由（`{キーのパス}: {理由}`）
    retry_reason: str | None = None


@dataclass(frozen=True)
class ExcludedRow:
    """行に閉じる違反で配信から除外した `documents[]` の 1 行。"""

    # `documents[]` の行の番号（0 始まり。除外する前の番号）
    index: int
    # 行の `id`
    kind: str
    # 違反ごとに `{キーのパス}: {理由}`
    errors: tuple[str, ...]


class SourceScope(BaseModel):
    """`sources[].scope` の `read`・`write`。"""

    model_config = ConfigDict(extra="forbid")

    read: list[str] = Field(default_factory=list[str])
    write: list[str] | None = None


class SourceStorage(BaseModel):
    """`sources[].storage`。"""

    model_config = ConfigDict(extra="forbid")

    type: StorageType


class OnConflictScript(BaseModel):
    """端末の設定の `sources[].direct_commit.on_conflict`。"""

    model_config = ConfigDict(extra="forbid")

    # コマンドと引数の並び。シェルを経由せずに実行する
    command: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)


class SourceDirectCommit(BaseModel):
    """端末の設定の `sources[].direct_commit`。"""

    model_config = ConfigDict(extra="forbid")

    # 直コミットを許可した全ての種類の呼べる作業場所の glob。既定はどの作業場所からも呼べない
    scope: list[str] = Field(default_factory=list[str])
    # 種類の ID → glob。記載した種類は `scope` の代わりに使用する
    kinds: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    # 作業場所を持たない書き込みの API から直コミットできる種類の ID。既定はどの種類もできない
    write_api_kinds: list[str] = Field(default_factory=list[str])
    # 作業場所を持たない書き込みの API から配信元の設定を直コミットできるか。既定はできない
    write_api_config: bool = False
    # 書き込みの API が衝突して修正をブランチに残した後に実行するスクリプト。
    # 端末の設定のファイルからだけ読み、端末の設定の API は受け取ったら断り、取得の応答は持たない
    on_conflict: OnConflictScript | None = None


class SourceEntry(BaseModel):
    """端末の設定の `sources[]` の 1 行。"""

    model_config = ConfigDict(extra="forbid")

    config: list[str]
    id: str | None = None
    enabled: bool = True
    scope: SourceScope = SourceScope()
    outside_read: bool = True
    # 省くと、配信元のフォルダが Git の作業ツリーの中なら git、外なら disk として扱う
    storage: SourceStorage | None = None
    # 配信元の設定の `direct_commit` が無い配信元では使用しない
    direct_commit: SourceDirectCommit = SourceDirectCommit()

    @field_validator("config", mode="before")
    @classmethod
    def _as_list(cls, value: object) -> object:
        """文字列 1 つで書かれたときも配列にする。"""
        return [value] if isinstance(value, str) else value


class SourcePatch(BaseModel):
    """1 行の変更で重ねるキー（送ったキーだけが `model_fields_set` に入る）。"""

    model_config = ConfigDict(extra="forbid")

    config: list[str] | None = None
    enabled: bool | None = None
    scope: SourceScope | None = None
    outside_read: bool | None = None
    storage: SourceStorage | None = None
    # scope・kinds を、SourceDirectCommit の model_fields_set で別々に重ねる
    direct_commit: SourceDirectCommit | None = None

    @field_validator("config", mode="before")
    @classmethod
    def _as_list(cls, value: object) -> object:
        """文字列 1 つで書かれたときも配列にする。"""
        return [value] if isinstance(value, str) else value


class TerminalConfig(BaseModel):
    """検証を通して既定値を埋めた端末の設定。"""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    file: Path
    version: str
    clone: Path
    state_dir: Path
    log_dir: Path
    # 待ち受けのポートの決定値（PROJECT_INDEX_PORT → port → 8786）
    listen_port: int
    # 出力するログのレベルの下限（PROJECT_INDEX_LOG_LEVEL → log_level → INFO）
    log_level: LogLevel
    port: int = 8786
    bind: str = "127.0.0.1"
    sources: list[SourceEntry] = Field(default_factory=list[SourceEntry])
    seen_retention_days: int = 7
    # リビジョンの書き出し全体の容量の上限（GB。1 GB = 1024^3 バイト）
    snapshot_max_gb: float = 10
    # 最後に使用してからこの日数を過ぎたリビジョンの書き出しを削除する
    snapshot_retention_days: int = 7
    # repo ごとに残すリビジョンの書き出しの数
    snapshot_keep: int = 20
    # 文書のキャッシュ全体が使用するメモリの上限（GB。1 GB = 1024^3 バイト）
    cache_max_gb: float = 2
    # 解析結果の保存先の容量の上限（GB。1 GB = 1024^3 バイト）
    parse_store_max_gb: float = 5
    script_timeout_sec: int = 30
    # 書き込み・削除で、要求を受けてからファイルを書き換え始めてよい上限（秒）
    write_deadline_sec: int = 32
    # 初めて指されたワークツリーの読み込みを待つ上限（秒）
    worktree_load_wait_sec: int = 22
    # `update` が mdmark の CLI を入れ直す参照（ブランチ・タグ・commit の SHA）
    mdmark_ref: str = "v0.17.2"
    # スキーマの properties に無い最上位のキー（ファイルの順）。値は持たない
    unknown_keys: list[str] = Field(default_factory=list[str])


class SettingsSourcesRequest(ApiModel):
    """PUT `/settings/sources` の本文。"""

    model_config = ConfigDict(extra="forbid")

    sources: list[SourceEntry]
    # 取得したときの端末の設定の内容のバージョン
    expected_version: str


class SettingsSourceAddRequest(ApiModel):
    """POST `/settings/sources` の本文。"""

    model_config = ConfigDict(extra="forbid")

    source: SourceEntry
    # 取得したときの端末の設定の内容のバージョン
    expected_version: str


class SettingsSourcePatchRequest(ApiModel):
    """PATCH `/settings/sources/{id}` の本文。"""

    model_config = ConfigDict(extra="forbid")

    # 取得したときの端末の設定の内容のバージョン（必須）
    expected_version: str
    source: SourcePatch


@dataclass(frozen=True)
class SourceAddResult:
    """配信元の 1 行の追加の戻り値。"""

    result: Literal["added", "exists"]
    # 同じ id の行の内容が同じか（`exists` のときだけ）
    same: bool | None = None
    # 再読み込みした後の配信元の状態（`added` のときだけ）
    statuses: list[SourceStatus] = field(default_factory=list[SourceStatus])
    # `added` は追加した後、`exists` は今の端末の設定の内容のバージョン
    version: str = ""


@dataclass(frozen=True)
class SourceWriteResult:
    """丸ごとの保存・1 行の変更・1 行の削除の戻り値。"""

    # 再読み込みした後の配信元の状態
    statuses: list[SourceStatus]
    # 書き換えた後の端末の設定の内容のバージョン
    version: str


class SourceViolation(ApiModel):
    """検証で除外した理由 1 件。"""

    path: str
    reason: str


class SourceConfigVersion(ApiModel):
    """設定のバージョンとサーバーが読み込めるバージョン。"""

    config: str
    server: str


class SettingsSourceStatus(ApiModel):
    """再読み込みした後の配信元 1 つの状態。"""

    id: str
    status: Literal["serving", "not_served", "disabled", "loading"]
    errors: list[SourceViolation] = Field(default_factory=list[SourceViolation])
    config_version: SourceConfigVersion | None = None


class SettingsWarning(ApiModel):
    """端末の設定の API の応答の `warnings[]` の 1 件。"""

    path: str
    reason: str


class SettingsSourcesResponse(ApiModel):
    """再読み込みした後の配信元ごとの状態。"""

    sources: list[SettingsSourceStatus]
    # 端末の設定の最上位の知らないキーの警告
    warnings: list[SettingsWarning] = Field(default_factory=list[SettingsWarning])

    @classmethod
    def from_statuses(
        cls, statuses: list[SourceStatus], warnings: list[SettingsWarning] | None = None
    ) -> SettingsSourcesResponse:
        """配信元の状態の並びと警告から作る。"""
        items: list[SettingsSourceStatus] = []
        for status in statuses:
            item = SettingsSourceStatus(
                id=status.id,
                status=status.status,
                errors=(
                    [SourceViolation(path=v.path, reason=v.rule) for v in status.errors]
                    if status.status == "not_served"
                    else []
                ),
            )
            if status.config_version is not None:
                config, server = status.config_version
                item.config_version = SourceConfigVersion(config=config, server=server)
            items.append(item)
        return cls(sources=items, warnings=list(warnings or []))


class SettingsSourcesWriteResponse(SettingsSourcesResponse):
    """PUT `/settings/sources` と PATCH・DELETE `/settings/sources/{id}` の応答。"""

    # 書き換えた後の端末の設定の内容のバージョン
    version: str

    @classmethod
    def from_result(
        cls, result: SourceWriteResult, warnings: list[SettingsWarning] | None = None
    ) -> SettingsSourcesWriteResponse:
        """書き換えの結果と警告から作る。"""
        return cls(
            sources=SettingsSourcesResponse.from_statuses(result.statuses).sources,
            warnings=list(warnings or []),
            version=result.version,
        )


class SettingsSourceAddResponse(ApiModel):
    """POST `/settings/sources` の応答。"""

    result: Literal["added", "exists"]
    same: bool | None = None
    sources: list[SettingsSourceStatus] = Field(default_factory=list[SettingsSourceStatus])
    version: str
    warnings: list[SettingsWarning] = Field(default_factory=list[SettingsWarning])


class SettingsSourceDirectCommit(ApiModel):
    """端末の設定の取得の `sources[].directCommit`（衝突したときのスクリプトを除く）。"""

    scope: list[str]
    kinds: dict[str, list[str]]
    write_api_kinds: list[str]
    write_api_config: bool

    @classmethod
    def from_domain(cls, direct_commit: SourceDirectCommit) -> Self | None:
        """端末の設定の行の `direct_commit` から応答の構造を作る。"""
        # 何も記載していない行（全て空で配信元の設定も直コミットできない）は応答に出さない
        if not (
            direct_commit.scope
            or direct_commit.kinds
            or direct_commit.write_api_kinds
            or direct_commit.write_api_config
        ):
            return None
        return cls(
            scope=list(direct_commit.scope),
            kinds={kind: list(globs) for kind, globs in direct_commit.kinds.items()},
            write_api_kinds=list(direct_commit.write_api_kinds),
            write_api_config=direct_commit.write_api_config,
        )


class SettingsSourceRow(ApiModel):
    """端末の設定の取得の `sources[]` の 1 行（行の値に配信元の状態を重ねたもの）。"""

    id: str | None
    config: list[str]
    enabled: bool
    scope: SourceScope
    status: Literal["serving", "not_served", "disabled", "pending_reload"]
    errors: list[SourceViolation] = Field(default_factory=list[SourceViolation])
    config_version: SourceConfigVersion | None = None
    outside_read: bool
    # 書いていない行は JSON にキーを出さない
    storage: SourceStorage | None = Field(default=None, exclude_if=lambda value: value is None)
    # 何も記載していない行は None にし、JSON にキーを出さない
    direct_commit: SettingsSourceDirectCommit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class SettingsSourcesView(ApiModel):
    """GET `/settings/sources` の応答。"""

    settings_path: str
    sources: list[SettingsSourceRow]
    # 行と同じ本文から求めた端末の設定の内容のバージョン
    version: str
    warnings: list[SettingsWarning] = Field(default_factory=list[SettingsWarning])


@dataclass(kw_only=True)
class TerminalConfigInvalidError(ProjectIndexError):
    """端末の設定が無い・YAML として読めない・スキーマに違反すること。"""

    status: ClassVar[int] = 422
    file: Path = Path()
    violations: list[Violation] = field(default_factory=list[Violation])


@dataclass(kw_only=True)
class SettingsVersionMismatchError(ProjectIndexError):
    """要求の内容のバージョンが、今の端末の設定の内容のバージョンと違うこと。"""

    status: ClassVar[int] = 409
    current: str = ""


@dataclass(kw_only=True)
class SourceRowNotFoundError(ProjectIndexError):
    """1 行の変更・削除で指した ID の行が端末の設定に無いこと。"""

    status: ClassVar[int] = 404
    source_id: str = ""
