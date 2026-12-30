"""書き込みと削除の要求・結果の型。"""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from project_index.features.access.types import CWD_DESCRIPTION, WORKTREE_DESCRIPTION
from project_index.features.validation.markdown import UncheckedKey
from project_index.features.write.operations import Operation, OperationInput
from project_index.shared.api_model import ApiModel
from project_index.shared.errors import Violation


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteViolation(Violation):
    """スキーマの説明を持てる書き込みの違反。"""

    # 違反した項目のスキーマの定義から取り出した説明（`title`・`description` など）
    schema: dict[str, object] | None = None


class CommitSpec(BaseModel):
    """`write_docs`・`delete_docs` の `commit`。"""

    model_config = ConfigDict(extra="forbid")

    message: str
    # `None` は配信元の設定の `direct_commit.branch`
    branch: str | None = None

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """空白だけの説明を断る。"""
        if not value.strip():
            message = "コミットの説明が空です"
            raise ValueError(message)
        return value


@dataclass(frozen=True)
class CommitResult:
    """直コミットでプッシュしたコミット。"""

    sha: str
    branch: str
    # プッシュが 1 回断られ、取得からやり直したか
    retried: bool


class WriteOptions(BaseModel):
    """`write_docs` の引数のうち、操作の並び以外。"""

    model_config = ConfigDict(extra="forbid")

    source: str | None = None
    worktree: str | None = Field(default=None, description=WORKTREE_DESCRIPTION)
    atomic: bool = True
    dry_run: bool = False
    cwd: str | None = Field(default=None, description=CWD_DESCRIPTION)
    session_id: str | None = None
    agent_id: str | None = None
    # 直コミット。`None` はコミットとプッシュをしない
    commit: CommitSpec | None = None


class WriteRequest(WriteOptions):
    """文字列の値が全て決まった `write_docs` の要求。"""

    operations: list[Operation]


class WriteToolRequest(WriteOptions):
    """文書の MCP の `write_docs` の引数（文字列の代わりにファイルを受ける）。"""

    operations: list[OperationInput]


@dataclass(frozen=True)
class ReferenceChange:
    """`rename` で書き換えた参照元の 1 か所。"""

    path: str
    before: str
    after: str


@dataclass(frozen=True)
class SkippedOperation:
    """違反にせず何もしなかった `unset` の要素・`remove_from` のキー 1 件。"""

    path: str
    reason: str


@dataclass(frozen=True)
class WriteResultItem:
    """操作 1 件の結果。"""

    index: int
    id: str | None
    status: Literal["created", "updated", "replaced", "renamed", "deleted", "failed"]
    version: str | None = None
    diff: str | None = None
    errors: list[Violation] = field(default_factory=list[Violation])
    unchecked: list[UncheckedKey] = field(default_factory=list[UncheckedKey])
    skipped: list[SkippedOperation] = field(default_factory=list[SkippedOperation])
    path: str | None = None
    renamed_from: str | None = None
    references: list[ReferenceChange] = field(default_factory=list[ReferenceChange])
    count: int | None = None


@dataclass(frozen=True)
class WriteResult:
    """`write_docs` が返すもの。"""

    applied: bool
    results: list[WriteResultItem]
    # `commit` を指定し `dry_run: false` で書き込んだときだけ
    commit: CommitResult | None = None


class DeleteTarget(BaseModel):
    """`delete_docs` の `targets` の 1 件。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    expected_version: str


class DeleteRequest(BaseModel):
    """`delete_docs` の引数。"""

    model_config = ConfigDict(extra="forbid")

    targets: list[DeleteTarget]
    source: str | None = None
    worktree: str | None = Field(default=None, description=WORKTREE_DESCRIPTION)
    on_referenced: Literal["fail", "unlink"] = "fail"
    atomic: bool = True
    dry_run: bool = False
    cwd: str | None = Field(default=None, description=CWD_DESCRIPTION)
    commit: CommitSpec | None = None


@dataclass(frozen=True)
class DeleteResult:
    """`delete_docs` が返すもの。"""

    applied: bool
    results: list[WriteResultItem]
    unlinked: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    commit: CommitResult | None = None


class SourceConfigWrite(ApiModel):
    """書き込みの API の `sourceConfig`（配信元の設定の書き換え）。"""

    model_config = ConfigDict(extra="forbid")

    # 書き換えた後の `project-index.yaml` の内容の全体
    content: str = Field(min_length=1)
    # 配信元の設定の原本の取得が返した `version`
    expected_version: str


@dataclass(frozen=True)
class SourceConfigResult:
    """配信元の設定の書き換えのバージョン・差分・再読み込み。"""

    version: str
    diff: str
    # プッシュした後に配信元を再読み込みしたとき `True`
    reloaded: bool
