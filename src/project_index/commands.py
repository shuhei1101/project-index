"""`project-index serve` 以外のサブコマンドの処理。"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse


EXIT_ROOT_NOT_FOUND = 2
EXIT_FILES_YAML_INVALID = 2


def run_files(args: argparse.Namespace) -> int:
    """`project-index files` の解析結果で範囲を集め、載せるファイルを 1 行ずつ出す。"""
    from project_index.features.documents.indexable import indexable_files

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for path in indexable_files(
        root, args.paths, exclude=args.exclude, exclude_paths=args.exclude_path
    ):
        print(path)
    return 0


def run_outline(args: argparse.Namespace) -> int:
    """`project-index outline` の解析結果でアウトラインを取り出し、1 ファイル 1 行の JSON で出す。"""
    from project_index.features.outline.service import outline_files, to_json_line

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for outline in outline_files(root, args.paths, exclude=args.exclude):
        print(to_json_line(outline))
    return 0


def run_links(args: argparse.Namespace) -> int:
    """`project-index links` の解析結果で本文が指すファイルを集め、1 ファイル 1 行の JSON で出す。"""
    from project_index.features.links.service import links_files, to_json_line

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    for file_links in links_files(root, args.paths, exclude=args.exclude):
        print(to_json_line(file_links))
    return 0


def run_skew(args: argparse.Namespace) -> int:
    """`project-index skew` の解析結果で行を読み、偏りを 1 つの JSON で出す。"""
    from project_index.features.skew.service import find_skew, load_rows, to_json
    from project_index.features.skew.types import SkewInputError

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        rows, draft_paths = load_rows(root, args.files_yaml, draft=args.draft)
    except SkewInputError as error:
        print(f"{error.path}: {error.reason}", file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    result = find_skew(rows, draft_paths=draft_paths, only_draft=args.only_draft)
    print(to_json(result))
    return 0


def run_changed(args: argparse.Namespace) -> int:
    """`project-index changed` の解析結果で変わったファイルを集め、起点とあわせて JSON で出す。"""
    from project_index.features.checkpoint import changed as changed_module
    from project_index.features.checkpoint.types import FilesYamlNotFoundError

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        result = changed_module.find_changed(root, args.files_yaml)
    except FilesYamlNotFoundError as error:
        print(str(error), file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    except ValueError as error:
        # 確認の時点の形が違う: キーと期待する型を示して終える
        print(f"{root / args.files_yaml}: checkpoint の {error}", file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    if result.missing_commit is not None:
        print(
            f"記録した commit {result.missing_commit} が無いため、"
            f"起点を {result.base.kind.value} に切り替えました",
            file=sys.stderr,
        )
    payload = {
        "base": {"kind": result.base.kind.value, "value": result.base.value},
        "files": list(result.files),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def run_checkpoint(args: argparse.Namespace) -> int:
    """`project-index checkpoint` の解析結果で確認の時点を記録し、記録した値を JSON で出す。"""
    from project_index.features.checkpoint import record as record_module
    from project_index.features.checkpoint.types import (
        FilesYamlNotFoundError,
        ReviewedFileNotFoundError,
    )

    root = Path(args.root)
    if not root.is_dir():
        print(f"{root}: フォルダがありません", file=sys.stderr)
        return EXIT_ROOT_NOT_FOUND
    try:
        checkpoint = record_module.record_checkpoint(
            root, args.files_yaml, reviewed=args.reviewed, now=datetime.now(UTC)
        )
    except (FilesYamlNotFoundError, ReviewedFileNotFoundError) as error:
        print(str(error), file=sys.stderr)
        return EXIT_FILES_YAML_INVALID
    # Git の配信元は commit と reviewed、Git 管理外は checked_at を出す
    if checkpoint.commit is not None:
        payload: dict[str, object] = {
            "commit": checkpoint.commit,
            "reviewed": [
                {"path": item.path, "sha256": item.sha256} for item in checkpoint.reviewed
            ],
        }
    else:
        checked_at = checkpoint.checked_at.isoformat() if checkpoint.checked_at else None
        payload = {"checked_at": checked_at}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def run_migrate(args: argparse.Namespace) -> int:
    """`project-index migrate` の解析結果で対象を決め、当てる手順を表示するか当てる。"""
    from project_index.features.migrate.service import (
        apply_migration,
        plan_migration,
        resolve_target,
    )
    from project_index.features.migrate.types import MigrationError
    from project_index.shared.settings import load_settings

    try:
        target = resolve_target(args.source, settings=load_settings())
        data, steps = plan_migration(target)
        # 手順を表示するだけで、書き換えない
        if args.plan:
            for step in steps:
                suffix = " [destructive]" if step.destructive else ""
                print(f"{step.version}: {step.description}{suffix}")
            return 0
        # `--record` は手順を当てず、バージョンだけを書き換える
        if args.record:
            backup = apply_migration(
                target, data, [], allow_destructive=False, now=datetime.now(UTC)
            )
            print(
                f"{target.file} の version を {target.current} にしました（バックアップ: {backup}）"
            )
            return 0
        if not steps:
            print(f"移し替えは要りません（version {target.current}）")
            return 0
        backup = apply_migration(
            target,
            data,
            steps,
            allow_destructive=args.allow_destructive,
            now=datetime.now(UTC),
        )
        print(
            f"{target.file} を version {target.current} に移し替えました（バックアップ: {backup}）"
        )
        return 0
    except MigrationError as error:
        print(str(error), file=sys.stderr)
        return error.exit_code
