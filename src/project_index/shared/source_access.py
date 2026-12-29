"""作業場所から使える配信元と権限の型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

AccessLevel = Literal["read", "write", "commit"]


@dataclass(frozen=True)
class SourceAccess:
    """今の作業場所から使える配信元 1 つと権限。"""

    source_id: str
    access: AccessLevel
    current: bool
    description: str
    when: list[str] = field(default_factory=list[str])
    # 今の作業場所から直コミットできる種類
    direct_commit_kinds: list[str] = field(default_factory=list[str])
