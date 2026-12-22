"""`POST /_admin/post-write` の本文・応答・判定の依頼の型と、通知の文面のプロンプトの ID・ルールの索引のファイル名。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from project_index.features.sources.types import DocumentTable

# 通知の文面を描画するプロンプト（content/prompts/hooks/post-write-notice.yaml）
NOTICE_PROMPT_ID = "hooks/post-write-notice"
# 配信元のフォルダの直下にあると、文面にルールの索引の 1 行を追加する rule-inject の索引
RULE_INDEX_FILE = "rules.yaml"


class PostWriteRequest(BaseModel):
    """ツール実行後のフックが送信する本文。"""

    # フックの入力に増えたキーを断らないよう、知らないキーは捨てる
    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(description="Claude Code のセッション ID")
    agent_id: str | None = Field(default=None, description="サブエージェントの ID")
    paths: list[str] = Field(min_length=1, description="書き込んだファイルの絶対パス")


class Notice(BaseModel):
    """通知するファイル 1 件の判定。"""

    path: str = Field(description="通知するファイルの絶対パス")
    source: str = Field(description="ファイルを含む配信元の ID")
    action: Literal["add_row", "update_row"] = Field(
        description="管理用の YAML に行が無ければ add_row、あれば update_row"
    )
    files_yaml: str = Field(
        description="行を持つ（持つべき）管理用の YAML の配信元の直下からのパス"
    )


class PostWriteResponse(BaseModel):
    """通知するファイルの判定と、文脈に追加する文面。"""

    notices: list[Notice] = Field(description="今回通知するファイル")
    additional_context: str = Field(description="notices が空なら空文字")


class JudgeTask(BaseModel):
    """判定の子プロセスへ 1 行の JSON で指定する、パス 1 件とその配信元の設定。"""

    path: str = Field(description="書き込んだファイルの絶対パス")
    source: str = Field(description="パスを含む最初の配信元の ID")
    base: Path = Field(
        description="文書の相対パスを解くフォルダ（ワークツリーの中なら、ワークツリーの側）"
    )
    relative: str = Field(description="base からのパス")
    documents: list[DocumentTable] = Field(description="documents[] のうち、有効な行")
    config_paths: list[str] = Field(description="設定ファイルの、配信元のフォルダからのパス")
    is_git: bool = Field(description="真なら、Git が無視するファイルを対象から除外する")


class JudgeReply(BaseModel):
    """判定の子プロセスが 1 行の JSON で返却する、依頼 1 件の結果。"""

    notice: Notice | None = Field(default=None, description="通知の対象でなければ None")
    error: str | None = Field(default=None, description="判定で出た例外のスタックトレース")


@dataclass(frozen=True, slots=True)
class JudgeOutcome:
    """1 回の要求の全てのパスの判定をまとめたもの。"""

    # 通知の対象に該当したパスの判定（依頼の順）
    notices: list[Notice]
    # 判定できなかったパスが 1 件でもあるか
    failed: bool


class JudgeFailedError(Exception):
    """パスの判定の結果を受け取れない。本文は終了コードか、例外のスタックトレース。"""
