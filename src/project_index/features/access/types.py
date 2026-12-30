"""作業場所からの権限と読み書きの場所の型。"""

from dataclasses import dataclass
from pathlib import Path

from project_index.features.sources.types import ServedSource
from project_index.shared.source_access import AccessLevel

# 文書の MCP のツールの入力のスキーマで、`cwd` の説明に入れる文
CWD_DESCRIPTION = (
    "作業場所。PreToolUse のフックがセッションの作業場所で上書きするため、指定しても使わない。"
    "ワークツリーを指すときは worktree を指定する"
)

# 文書の MCP のツールの入力のスキーマで、`worktree` の説明に入れる文
WORKTREE_DESCRIPTION = (
    "対象のワークツリーか、その中のパス。存在する絶対パスで指定する。"
    "絶対パスは describe(source) が返却する一覧で確認できる"
)


@dataclass(frozen=True)
class Workplace:
    """作業場所がどの配信元のクローン本体かワークツリーか。"""

    cwd: Path | None
    source_id: str | None
    worktree: Path | None


@dataclass(frozen=True)
class Target:
    """1 つの配信元をどこから読み書きするか。"""

    source: ServedSource
    base: Path
    ref: str | None
    worktree: Path | None
    access: AccessLevel
    outside_scope: bool = False
    commit: str | None = None

    @property
    def config_base(self) -> Path:
        """読む場所の中の設定ファイルのフォルダを返す（ワークツリーでも同じ相対位置）。"""
        return self.base / self.source.config_dir


def script_at(target: Target) -> tuple[Path, str] | None:
    """クローン本体で動かすスクリプトを取り出す commit（クローン本体と `config_commit`）を返す。"""
    source = target.source
    if target.worktree is not None or source.main_root is None or source.config_commit is None:
        return None
    return source.main_root, source.config_commit
