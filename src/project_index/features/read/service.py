"""読み取り API の配信元の設定・文書の一覧・文書の取得・検討事項の取得。"""

from __future__ import annotations

import dataclasses
import logging
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from project_index.features.convert.decisions import DECISION_DOCS_DIR, DECISION_ID
from project_index.features.documents.common_keys import (
    COMMON_KEY_ADAPTERS,
    mismatched_common_keys,
)
from project_index.features.read.types import (
    ConversionError,
    DecisionItem,
    DecisionResponse,
    DocumentCommonKeys,
    DocumentListEntry,
    DocumentListItem,
    DocumentListResponse,
    DocumentValueResponse,
    GitHubTarget,
    SourceConfigDirectCommit,
    SourceConfigResponse,
    SourceDecisions,
    SourceDiff,
    SourceDocumentRow,
    SourceNav,
)
from project_index.features.search.search_exclude import exclusion_flags
from project_index.shared.errors import DecisionNotFoundError, DocumentNotFoundError
from project_index.shared.hashing import value_hash
from project_index.shared.narrowing import as_optional_str

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from project_index.features.access.types import Target
    from project_index.features.convert.service import ConvertService
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import Document, LoadProblem
    from project_index.features.sources.types import ServedSource


logger = logging.getLogger(__name__)


def get_source_config(
    target: Target, *, store: DocumentStore, schemas: bool = False
) -> SourceConfigResponse:
    """配信元の設定のうち画面が使うキーと、求めたときだけ行ごとの種類のスキーマを返す。"""
    config = target.source.config
    github = (
        GitHubTarget(
            repository=config.github_repository, issue_labels=list(config.github_issue_labels)
        )
        if config.github_repository
        else None
    )
    return SourceConfigResponse(
        # コンストラクタに既定値を指定すると記載したキーとして扱われるため model_validate で作る
        nav=SourceNav.model_validate(config.nav) if config.nav is not None else None,
        documents=[SourceDocumentRow.from_domain(row) for row in config.documents],
        decisions=SourceDecisions(folders=list(config.decision_folders)),
        github=github,
        diff=SourceDiff(ignore_keys=list(config.diff_ignore_keys)),
        # 書き込みの API が本文の直コミットを断る種類と同じ値（direct_commit が無い配信元は空）
        direct_commit=SourceConfigDirectCommit(
            metadata_only_kinds=(
                list(config.direct_commit.metadata_only_kinds) if config.direct_commit else []
            )
        ),
        schemas=(
            {row.id: store.row_schema(target, row.id) for row in config.documents if row.enabled}
            if schemas
            else None
        ),
    )


def _tag_names(tags: object) -> list[str]:
    """メタデータの `tags` を文字列の並びにする（並びでなければ空）。"""
    if not isinstance(tags, list):
        return []
    return [str(tag) for tag in cast("list[object]", tags)]


def common_keys_of(metadata: Mapping[str, object], *, path: str) -> DocumentCommonKeys:
    """文書の `metadata` のうち、宣言した型に合う値だけを文書の共通のキーにする。"""
    mismatched = mismatched_common_keys(metadata)
    for key, value_type in mismatched:
        logger.warning(
            "文書の共通のキーの型が合わないので除きました: %s の %s（%s）", path, key, value_type
        )
    excluded = {key for key, _ in mismatched}
    matched = {
        key: value
        for key, value in metadata.items()
        if key in COMMON_KEY_ADAPTERS and key not in excluded
    }
    return DocumentCommonKeys.model_validate(matched)


def _metadata(
    document: Document, *, kind_title: str | None, common_keys: bool
) -> DocumentListItem:
    """文書の ID・パス・種類・種類の表示名・共通のメタデータと、求めたときだけ共通のキーを一覧の 1 件にする。"""
    metadata = document.metadata
    return DocumentListItem(
        id=document.id,
        path=document.path,
        kind=document.kind,
        kind_title=kind_title,
        name=str(metadata.get("name") or document.id),
        description=as_optional_str(metadata.get("description")),
        tags=_tag_names(metadata.get("tags")),
        visibility=as_optional_str(metadata.get("visibility")),
        body_path=document.body_path,
        common_keys=common_keys_of(metadata, path=document.path) if common_keys else None,
    )


def _ref_name(target: Target) -> str:
    """応答の `ref` に出すリビジョンの名前を返す（Git 管理外の配信元は空）。"""
    source = target.source
    if not source.is_git:
        return ""
    return target.ref or source.config.default_ref


def _entry(
    document: Document,
    *,
    kind_title: str | None,
    values: bool,
    common_keys: bool,
    excluded: bool,
) -> DocumentListEntry:
    """文書のメタデータに、バージョンと除く文書か、求めたときだけ値を加える。"""
    return DocumentListEntry(
        **_metadata(document, kind_title=kind_title, common_keys=common_keys).model_dump(),
        version=document.version,
        value=document.data if values else None,
        excluded=excluded,
    )


def list_documents(
    target: Target, *, store: DocumentStore, values: bool = False, common_keys: bool = False
) -> DocumentListResponse:
    """読み取りの場所の文書の ID・パス・種類・メタデータ・バージョンを、`documents[]` の行の順に返す。"""
    # 文書の一覧はリビジョンを書き出さずに commit の blob から読む
    loaded = store.load(target, from_blobs=True)
    rows = target.source.config.documents
    order = {row.id: index for index, row in enumerate(rows)}
    # 種類の表示名は、ref によらず配信中の配信元の設定の行を参照する
    kind_titles = {row.id: row.title for row in rows}
    documents = sorted(
        loaded.documents, key=lambda found: (order.get(found.kind, len(order)), found.path)
    )
    # 除外の判定の種類のスキーマは起動時のスキーマから参照し、リビジョンを書き出さない
    today = datetime.now(UTC).astimezone().date()
    startup = dataclasses.replace(target, ref=None, worktree=None)
    flags = exclusion_flags(target, documents, store=store, today=today, schema_target=startup)
    return DocumentListResponse(
        ref=_ref_name(target),
        documents=[
            _entry(
                found,
                kind_title=kind_titles.get(found.kind),
                values=values,
                common_keys=common_keys,
                excluded=flag,
            )
            for found, flag in zip(documents, flags, strict=True)
        ],
    )


def _unreadable(problems: Sequence[LoadProblem], path: str) -> LoadProblem | None:
    """パス（拡張子を落とした形も含む）が `path` と同じ、YAML を読めなかったファイルを探す。"""
    return next(
        (
            problem
            for problem in problems
            if problem.reason == "unreadable"
            and path in (problem.path, PurePosixPath(problem.path).with_suffix("").as_posix())
        ),
        None,
    )


def _kind_of(source: ServedSource, file: str) -> str:
    """ファイルのパスが当たる文書の行の ID を返す（当たる行が無ければ空）。"""
    for row in source.config.documents:
        if row.matches(file):
            return row.id
    return ""


def _updated_at(target: Target, path: str, store: DocumentStore) -> datetime:
    """ファイルを最後に変えた commit の日時を返し、Git の管理外の配信元だけファイルの更新日時にする。"""
    committed = store.file_updated(target, path)
    # Git の配信元: そのリビジョンでファイルを最後に変えた commit（リビジョンを指すときは作業ツリーを stat しない）
    if committed is not None:
        return committed
    # Git の管理外の配信元: 読むフォルダのファイルの更新日時
    file = target.source.root / path
    return datetime.fromtimestamp(file.stat().st_mtime, tz=UTC)


def _file_text(file: Path) -> str | None:
    """ファイルの本文を返し、読み込めない・UTF-8 でないファイル（SQLite のファイルを含む）は `None` を返す。"""
    try:
        return file.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def get_document(
    target: Target,
    path: str,
    *,
    doc_id: str | None = None,
    store: DocumentStore,
    converter: ConvertService,
) -> DocumentValueResponse:
    """パスの文書の値・種類のスキーマ・メタデータを返し、`converters[]` を指す種類だけ変換する。"""
    source = target.source
    # Git のリビジョンは保持した読み込みの結果の索引で引き、配信元の全ての文書を照合しない
    document = store.find_page(target, path, doc_id=doc_id)
    # 文書が無い: YAML を読めなかったファイルなら読めなかった位置を返し、それも無ければ 404
    if document is None:
        broken = _unreadable(store.load(target).problems, path)
        if broken is None:
            raise DocumentNotFoundError(message=f"文書がありません: {path}", missing=[path])
        return DocumentValueResponse(
            source=source.id,
            ref=_ref_name(target),
            path=broken.path,
            value=None,
            schema=None,
            metadata=None,
            conversion_error=ConversionError(
                reason="invalid_yaml",
                kind=_kind_of(source, broken.path),
                detail=broken.detail,
                file=broken.path,
                line=broken.line,
                column=broken.column,
            ),
            content=_file_text(store.read_root(target) / broken.path),
            updated_at=_updated_at(target, broken.path, store),
        )
    # 種類が converters[] を指すときだけ、スクリプトの Markdown か変換の失敗を入れる
    markdown: str | None = None
    failure: ConversionError | None = None
    # 種類の行は配信中の配信元の設定を参照する（ref を指しても同じ行）
    table = source.table(document.kind)
    if table.converter is not None:
        converted = converter.convert(target, document)
        if converted.failure is not None:
            failure = ConversionError.model_validate(dataclasses.asdict(converted.failure))
        else:
            markdown = converted.markdown
    is_row = document.body_path is not None
    return DocumentValueResponse(
        source=source.id,
        ref=_ref_name(target),
        path=document.path,
        value=document.data,
        schema=store.row_schema(target, document.kind),
        metadata=_metadata(document, kind_title=table.title, common_keys=True),
        body=document.body if is_row else None,
        body_path=document.body_path,
        # 1 ファイル 1 文書の行の文書: ローダーが読み込んだファイルの内容（`records` の行・SQLite の表の行は要素の番号を持つ）
        content=document.body if document.record_index is None else None,
        markdown=markdown,
        conversion_error=failure,
        updated_at=document.updated
        or _updated_at(target, document.body_path or document.path, store),
        # 書き込みの照合と同じ計算で、最上位のキーごとのバージョンを入れる
        item_versions={key: value_hash(value) for key, value in document.data.items()},
    )


def _decision_files(source: ServedSource) -> dict[str, list[tuple[str, Path]]]:
    """`decisions.folders` ごとに、検討事項の ID と文書のパスを集める。"""
    # 相対パスはメインのリポジトリの直下から数える（find_decisions と同じ）
    base = source.main_root or source.repo_root or source.root
    found: dict[str, list[tuple[str, Path]]] = defaultdict(list)
    for folder in source.config.decision_folders:
        docs = (base / folder) / DECISION_DOCS_DIR
        # 無いフォルダは検討事項を持たないものとして飛ばす
        if not docs.is_dir():
            continue
        for file in sorted(docs.glob("*.md")):
            if file.is_file() and DECISION_ID.fullmatch(file.stem):
                found[file.stem].append((folder, file))
    return found


def list_decisions(source: ServedSource) -> list[DecisionItem]:
    """`decisions.folders` にある検討事項の ID と、ID ごとに当たるフォルダの数を返す。"""
    return [
        DecisionItem(id=decision, folders=len(files))
        for decision, files in sorted(_decision_files(source).items())
    ]


def get_decision(source: ServedSource, decision_id: str) -> DecisionResponse:
    """`decisions.folders` のうちちょうど 1 つのフォルダにある検討事項の文書の本文を返す。"""
    # 形式に当たらない ID は、フォルダの外を指さないようにファイルを読まずに断る
    if not DECISION_ID.fullmatch(decision_id):
        raise DecisionNotFoundError(
            message=f"{decision_id}: 検討事項の文書がありません", reason="not_found"
        )
    files = _decision_files(source).get(decision_id, [])
    # 0 個: 無い
    if not files:
        raise DecisionNotFoundError(
            message=f"{decision_id}: 検討事項の文書がありません", reason="not_found"
        )
    # 2 個以上: どのフォルダの文書か決まらない
    if len(files) > 1:
        raise DecisionNotFoundError(
            message=f"{decision_id}: 検討事項の文書が 1 つに決まりません",
            reason="ambiguous",
            folders=[folder for folder, _ in files],
        )
    folder, file = files[0]
    return DecisionResponse(id=decision_id, folder=folder, body=file.read_text(encoding="utf-8"))
