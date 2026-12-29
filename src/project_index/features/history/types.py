"""リビジョンと変更の型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# `git ls-tree` のシンボリックリンクのモード
SYMLINK_MODE = "120000"


@dataclass(frozen=True)
class ResolvedRef:
    """渡されたリビジョンと、解いた commit とその日時。"""

    input: str
    commit: str
    date: datetime


@dataclass(frozen=True)
class NamedRef:
    """ブランチかタグの名前と commit。"""

    name: str
    commit: str


@dataclass(frozen=True)
class CommitSummary:
    """最近の commit 1 つ。"""

    commit: str
    date: str
    subject: str


class RefList(BaseModel):
    """リビジョンの一覧。"""

    git: bool
    default_ref: str
    branches: list[NamedRef] = Field(default_factory=list[NamedRef])
    tags: list[NamedRef] = Field(default_factory=list[NamedRef])
    commits: list[CommitSummary] = Field(default_factory=list[CommitSummary])


@dataclass(frozen=True)
class FileChange:
    """区間で変わったファイル 1 つ。"""

    path: str
    change: Literal["added", "modified", "deleted"]


@dataclass(frozen=True)
class CommitStep:
    """区間の中の commit 1 つと、最初の親。"""

    commit: str
    date: datetime
    parent: str
    parent_date: datetime


@dataclass(frozen=True)
class FileDates:
    """ファイルが最初に入った commit と最後に変わった commit の日時。"""

    created: datetime
    updated: datetime


@dataclass(frozen=True)
class TreeEntry:
    """commit の木の 1 つの項目（`git ls-tree -l` の 1 行）。"""

    # `100644`・`100755`・`SYMLINK_MODE`・`040000`（フォルダ）など
    mode: str
    kind: Literal["blob", "tree", "commit"]
    sha: str
    # blob の大きさ（バイト）。blob でない項目は None
    size: int | None


@dataclass(frozen=True)
class WorktreeInfo:
    """ワークツリーのパスと checkout しているブランチ。"""

    path: str
    branch: str | None
