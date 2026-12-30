"""配信元の設定のファイルの検索と、端末の設定によらない配信元の組み立て。"""

import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from project_index.features.admin.types import (
    CandidateSource,
)
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.assemble import assemble_source
from project_index.shared.errors import (
    ConfigNotFoundError,
    ConfigParseError,
    InvalidArgumentError,
    Violation,
)
from project_index.shared.narrowing import is_dict
from project_index.shared.paths import normalize_path
from project_index.shared.yaml_io import YamlLoadError, load_yaml

if TYPE_CHECKING:
    from project_index.features.settings.types import StorageType
    from project_index.features.sources.schema_ref import SchemaRefLookup


CONFIG_FILE = "project-index.yaml"


# 移行の間だけ、`project-index.yaml` が無いフォルダで読む名前
LEGACY_CONFIG_FILE = "dev-docs.yaml"


def find_config_file(root: Path) -> Path:
    """配信元のフォルダの設定のファイルを、`project-index.yaml`・`dev-docs.yaml` の順に探す。"""
    file = root / CONFIG_FILE
    legacy = root / LEGACY_CONFIG_FILE
    # `project-index.yaml` が無く `dev-docs.yaml` がある: 移行前の名前を読む
    if not file.is_file() and legacy.is_file():
        return legacy
    return file


def resolve_path_argument(path: str) -> Path:
    """引数の `path` が絶対パスであることを検証し、正規化したパスを返す。"""
    # 絶対パスでない: サーバーの作業場所を基準に解決すると、別の配信元を指すため断る
    if not os.path.isabs(path):
        raise InvalidArgumentError(
            message="引数が正しくありません: 1 件",
            violations=[
                Violation(
                    path="path",
                    rule=f"{path!r} は絶対パスではありません",
                    fix="絶対パスで指定してください",
                )
            ],
        )
    return normalize_path(path)


def load_candidate(
    path: str,
    *,
    config: str | None,
    lookup: SchemaRefLookup | None = None,
    storage: StorageType | None = None,
) -> CandidateSource:
    """パスか書く前の設定の文字列から、端末の設定によらず配信元を組み立てる。"""
    target = resolve_path_argument(path)
    # `.yaml` で終わるパスは設定のファイル、それ以外は配信元のフォルダ
    root, config_file = (
        (target.parent, target) if target.suffix == ".yaml" else (target, find_config_file(target))
    )
    if config is not None:
        text = config
    elif not config_file.is_file():
        raise ConfigNotFoundError(
            message=f"{config_file}: project-index.yaml がありません",
            path=str(config_file),
            next_steps=["/project-index:setup で配信元を追加してください"],
        )
    else:
        text = config_file.read_text(encoding="utf-8")
    try:
        value = load_yaml(text, file=str(config_file))
    except YamlLoadError as error:
        raise ConfigParseError(message=str(error), line=error.line, column=error.column) from error
    config_version = str(value["version"]) if is_dict(value) and "version" in value else None
    # 書く前の設定は、使い捨てのフォルダに書いて読む（相対パスは配信元のフォルダから解く）
    with tempfile.TemporaryDirectory() as directory:
        file = config_file
        if config is not None:
            file = Path(directory) / CONFIG_FILE
            file.write_text(text, encoding="utf-8")
        served, loaded, violations = assemble_source(
            [file],
            source_id=None,
            scope_read=[],
            scope_write=None,
            root_override=root,
            lookup=lookup,
            storage=storage,
            exclusion_check=search_exclude_violations,
        )
    if loaded is None:
        return CandidateSource(
            root=root,
            config_version=config_version,
            violations=violations,
            script_violations=[],
            source=None,
        )
    # スクリプトの確かめの失敗は、スクリプトのコマンドを違反の場所にして持つ
    script_violations = [
        Violation(path=_command(loaded, violation.path), rule=violation.rule)
        for violation in violations
    ]
    return CandidateSource(
        root=root,
        config_version=config_version,
        violations=[],
        script_violations=script_violations,
        source=served,
    )


def _command(config: object, key_path: str) -> str:
    """`converters[0]` のような場所から、スクリプトのコマンドを空白でつないだ文字列にする。"""
    table, _, rest = key_path.partition("[")
    rows = getattr(config, table, [])
    return " ".join(rows[int(rest.rstrip("]"))].run)
