from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from project_index import reload as reload_module
from project_index.features.convert.service import ConvertService
from project_index.features.describe.source_checks import SourceChecks
from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.sources.registry import SourceRegistry
from project_index.features.validation.service import DocumentChecker
from project_index.reload import (
    discard_source_caches,
    reload_changed_sources,
    reload_sources,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path

    import pytest

    from project_index.features.settings.types import SourceEntry, SourceStatus, TerminalConfig
    from project_index.features.sources.types import ServedSource


SYNC_SCHEMA = "title: rule\ntype: object\nproperties:\n  id: {type: string}\nrequired: [id]\n"


SYNC_RULES_CONFIG = (
    "name: {name}\n"
    "documents:\n"
    "  - id: rules\n"
    "    paths: [docs/rule/*.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    metadata:\n"
    "      name: title\n"
)


SYNC_SRC_CONFIG = (
    "  - id: src\n"
    "    paths: [src/files.yaml]\n"
    "    schema: schemas/rule.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """記録した警告のログの本文を返す。"""
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def _wait_until(predicate: Callable[[], bool], timeout: float = 30) -> None:
    """`predicate` が真になるまで待つ（`timeout` 秒を超えたら AssertionError）。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "待ち時間の上限を超えた"
        time.sleep(0.05)


class _Recorder:
    """呼ばれた順を共有の記録へ残す部品の偽物。"""

    def __init__(
        self, name: str, calls: list[str], statuses: list[SourceStatus] | None = None
    ) -> None:
        self._name = name
        self._calls = calls
        # `retain_sources` に指定された配信元の ID
        self.retained: list[set[str]] = []
        self._statuses = statuses or []

    def reload(self, terminal: TerminalConfig) -> list[SourceStatus]:
        self._calls.append(f"{self._name}.reload")
        return self._statuses

    def served(self) -> list[object]:
        return []

    def clear(self) -> None:
        self._calls.append(f"{self._name}.clear")

    def retain_sources(self, kept: Collection[str]) -> None:
        self._calls.append(f"{self._name}.retain_sources")
        self.retained.append(set(kept))


def test_reload_sources(
    tmp_path: Path,
    make_terminal_config: Callable[..., TerminalConfig],
    make_status: Callable[..., SourceStatus],
) -> None:
    """再読み込みしてからキャッシュを捨てる（正常系）。"""
    # 準備
    calls: list[str] = []
    statuses = [make_status("sample", 0)]
    registry = _Recorder("registry", calls, statuses)
    # 実行
    result = reload_sources(
        make_terminal_config(),
        registry=registry,  # pyright: ignore[reportArgumentType]
        store=_Recorder("store", calls),  # pyright: ignore[reportArgumentType]
        checker=_Recorder("checker", calls),  # pyright: ignore[reportArgumentType]
        converter=_Recorder("converter", calls),  # pyright: ignore[reportArgumentType]
        checks=SourceChecks(),
        snapshots=SnapshotStore(tmp_path / "snapshots"),
    )
    # 検証
    assert calls[0] == "registry.reload"
    assert sorted(calls[1:]) == ["checker.clear", "converter.clear", "store.clear"]
    assert result == statuses


def test_reload_sources_when_out_of_sync(
    tmp_path: Path,
    write_files: Callable[[Path, dict[str, str]], None],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """メタデータのずれを警告のログに書く（正常系）。"""
    # 準備
    from project_index.reload import log_source_check

    write_files(
        tmp_path / "sample",
        {
            "project-index.yaml": SYNC_RULES_CONFIG.format(name="sample") + SYNC_SRC_CONFIG,
            "schemas/rule.schema.yaml": SYNC_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\ntitle: 文書 1\n",
            "docs/rule/doc-2.yaml": "id: doc-2\n",
            "src/files.yaml": (
                "files:\n  - path: a.py\n    related:\n      - to: src/none.py\n  - path: c.py\n"
            ),
            "src/a.py": "a = 1\n",
            "src/d.py": "d = 4\n",
            "src/sub/e.py": "e = 5\n",
        },
    )
    write_files(
        tmp_path / "clean",
        {
            "project-index.yaml": SYNC_RULES_CONFIG.format(name="clean"),
            "schemas/rule.schema.yaml": SYNC_SCHEMA,
            "docs/rule/doc-1.yaml": "id: doc-1\ntitle: 文書 1\n",
        },
    )
    terminal = make_terminal_config(
        sources=[
            make_entry(str(tmp_path / "sample" / "project-index.yaml")),
            make_entry(str(tmp_path / "clean" / "project-index.yaml")),
        ]
    )
    snapshots = SnapshotStore(tmp_path / "snapshots")
    store = DocumentStore(snapshots)
    checks = SourceChecks(on_checked=log_source_check)
    # 実行
    with caplog.at_level(logging.WARNING):
        statuses = reload_sources(
            terminal,
            registry=SourceRegistry(exclusion_check=search_exclude_violations),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            converter=ConvertService(tmp_path / "converted", store, 10),
            checks=checks,
            snapshots=snapshots,
        )
        _wait_until(lambda: not checks.checking)
    # 検証
    warnings = _warnings(caplog)
    sample = [message for message in warnings if "sample" in message]
    assert len(sample) == 4
    assert any("name（title）" in message and "1" in message for message in sample)
    assert any(
        "src: src/d.py" in message and "src: src/sub/e.py" in message and "2" in message
        for message in sample
    )
    assert any("c.py" in message and "1" in message for message in sample)
    assert any("src: src/a.py: src/none.py" in message and "1" in message for message in sample)
    assert [message for message in warnings if "clean" in message] == []
    assert [status.status for status in statuses] == ["serving", "serving"]


def test_reload_sources_when_alias_and_nav(
    tmp_path: Path,
    make_alias_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """エイリアスのキーと nav の条件の警告（正常系）。"""
    # 準備
    from project_index.reload import log_source_check

    config = make_alias_source_dir(broken=True, none_nav=True)
    terminal = make_terminal_config(sources=[make_entry(str(config))])
    snapshots = SnapshotStore(tmp_path / "snapshots")
    store = DocumentStore(snapshots)
    checks = SourceChecks(on_checked=log_source_check)
    # 実行
    with caplog.at_level(logging.WARNING):
        statuses = reload_sources(
            terminal,
            registry=SourceRegistry(exclusion_check=search_exclude_violations),
            store=store,
            checker=DocumentChecker(store, timeout_sec=10),
            converter=ConvertService(tmp_path / "converted", store, 10),
            checks=checks,
            snapshots=snapshots,
        )
        _wait_until(lambda: not checks.checking)
    # 検証
    warnings = [message for message in _warnings(caplog) if "sample" in message]
    alias = [
        message
        for message in warnings
        if "docs/term/broken.yaml" in message and "文字列か文字列の並びではありません" in message
    ]
    nav = [message for message in warnings if "nav.tabs[1].items[0].auto.filter" in message]
    assert len(alias) == 1
    assert "aliases" in alias[0]
    assert len(nav) == 1
    assert "none:" in nav[0]
    assert [status.status for status in statuses] == ["serving"]


def test_log_source_check(
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ずれのある並びだけを警告のログに書く（正常系）。"""
    # 準備
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.types import SyncReport
    from project_index.reload import log_source_check

    source = make_served_source(id="sample")
    check = SourceCheck(
        report=SyncReport(
            source_id="sample",
            missing_refs=[],
            unindexed_files=["src: src/d.py"],
            missing_body_files=[],
            unresolved_related=[],
            alias_violations=[],
        ),
        nav=[],
    )
    # 実行
    with caplog.at_level(logging.WARNING):
        log_source_check(source, check)
    # 検証
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "sample" in warnings[0]
    assert "1" in warnings[0]
    assert "src: src/d.py" in warnings[0]


def test_log_source_check_when_duplicate_files(
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """重なったファイルを警告のログに書く（正常系）。"""
    # 準備
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.types import SyncReport
    from project_index.reload import log_source_check

    source = make_served_source(id="sample")
    check = SourceCheck(
        report=SyncReport(source_id="sample", duplicate_files=["src/a.py: src・py"]),
        nav=[],
    )
    # 実行
    with caplog.at_level(logging.WARNING):
        log_source_check(source, check)
    # 検証
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "2 つ以上の行が文書にするファイル" in warnings[0]
    assert "1" in warnings[0]
    assert "src/a.py: src・py" in warnings[0]


def test_log_source_check_when_duplicate_ids(
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """重なった ID を警告のログに書く（正常系）。"""
    # 準備
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.types import SyncReport
    from project_index.reload import log_source_check

    source = make_served_source(id="sample")
    check = SourceCheck(
        report=SyncReport(
            source_id="sample", duplicate_ids=["a: rules（docs/a.yaml）・rules（docs/b.yaml）"]
        ),
        nav=[],
    )
    # 実行
    with caplog.at_level(logging.WARNING):
        log_source_check(source, check)
    # 検証
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "ID が重なる文書" in warnings[0]
    assert "1" in warnings[0]
    assert "a: rules（docs/a.yaml）・rules（docs/b.yaml）" in warnings[0]


def _wait_checked(checks: SourceChecks) -> None:
    """裏の検査が済むまで、上限 30 秒で待つ。"""
    deadline = time.monotonic() + 30
    while checks.checking and time.monotonic() < deadline:
        time.sleep(0.05)


def test_check_and_export_later(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    write_files: Callable[[Path, dict[str, str]], None],
    sample_files: dict[str, str],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """裏で検査し、Git の配信元だけを書き出す（正常系）。"""
    # 準備
    from project_index.reload import check_and_export_later

    repo = git_repo(
        {
            **sample_files,
            "project-index.yaml": sample_files["project-index.yaml"].replace("sample", "a"),
        }
    )
    write_files(
        tmp_path / "b",
        {
            **sample_files,
            "project-index.yaml": sample_files["project-index.yaml"].replace("sample", "b"),
        },
    )
    terminal = make_terminal_config(
        sources=[
            make_entry(str(repo / "project-index.yaml"), source_id="a"),
            make_entry(str(tmp_path / "b" / "project-index.yaml"), source_id="b"),
        ]
    )
    registry = SourceRegistry(exclusion_check=search_exclude_violations)
    registry.reload(terminal)
    snapshots = SnapshotStore(tmp_path / "snapshots")
    store = DocumentStore(snapshots)
    checks = SourceChecks()
    commit = registry.get("a").config_commit
    # 実行
    thread = check_and_export_later(
        registry.served(), store=store, checks=checks, snapshots=snapshots
    )
    thread.join(timeout=30)
    _wait_checked(checks)
    # 検証
    assert checks.get("a") is not None
    assert checks.get("b") is not None
    assert [path.name for path in (tmp_path / "snapshots").glob("*/*")] == [commit]


class _ChangedRegistry:
    """`reload_changed` の前後で配信中の配信元を入れ替える配信元の一覧の偽物。"""

    def __init__(
        self,
        calls: list[str],
        before: list[ServedSource],
        after: list[ServedSource],
        statuses: list[SourceStatus],
        *,
        make_builtin: Callable[[], ServedSource],
    ) -> None:
        self._calls = calls
        self._served = before
        self._after = after
        self._statuses = statuses
        self._make_builtin = make_builtin
        self._builtin = make_builtin()

    def reload_changed(self, terminal: TerminalConfig) -> list[SourceStatus]:
        self._calls.append("registry.reload_changed")
        self._served = self._after
        # 組み込みの配信元は、再読み込みのたびに作り直される
        self._builtin = self._make_builtin()
        return self._statuses

    def served(self) -> list[ServedSource]:
        return self._served

    def docs_served(self) -> list[ServedSource]:
        return [*self._served, self._builtin]

    def statuses_with_loading(self) -> list[SourceStatus]:
        return self._statuses


def _record_checked(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """裏の検査と書き出しの開始を、指定された配信元の ID を記録する偽物にする。"""
    checked: list[list[str]] = []

    def fake_check_and_export_later(
        sources: list[ServedSource], *, store: object, checks: object, snapshots: object
    ) -> None:
        checked.append([source.id for source in sources])

    monkeypatch.setattr(reload_module, "check_and_export_later", fake_check_and_export_later)
    return checked


def test_reload_changed_sources(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """変わった行を再読み込みしてから、変わっていない配信元のキャッシュを残す（正常系）。"""
    # 準備
    calls: list[str] = []
    a = make_served_source(id="a")
    b = make_served_source(id="b")
    statuses = [make_status("a", 0), make_status("b", 1)]
    registry = _ChangedRegistry(
        calls,
        [a],
        [a, b],
        statuses,
        make_builtin=lambda: make_served_source(id="project-index", builtin=True),
    )
    parts = [_Recorder(name, calls) for name in ("store", "checker", "converter")]
    checked = _record_checked(monkeypatch)
    # 実行
    result = reload_changed_sources(
        make_terminal_config(),
        registry=registry,  # pyright: ignore[reportArgumentType]
        store=parts[0],  # pyright: ignore[reportArgumentType]
        checker=parts[1],  # pyright: ignore[reportArgumentType]
        converter=parts[2],  # pyright: ignore[reportArgumentType]
        checks=SourceChecks(),
        snapshots=_Recorder("snapshots", calls),  # pyright: ignore[reportArgumentType]
    )
    # 検証
    assert calls[0] == "registry.reload_changed"
    assert sorted(calls[1:]) == [
        "checker.retain_sources",
        "converter.retain_sources",
        "store.retain_sources",
    ]
    assert [part.retained for part in parts] == [[{"a"}]] * 3
    assert checked == [["b"]]
    assert result == statuses


def test_reload_changed_sources_when_deleted(
    monkeypatch: pytest.MonkeyPatch,
    make_terminal_config: Callable[..., TerminalConfig],
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """削除した配信元のキャッシュを捨てる（正常系）。"""
    # 準備
    calls: list[str] = []
    a = make_served_source(id="a")
    b = make_served_source(id="b")
    registry = _ChangedRegistry(
        calls,
        [a, b],
        [a],
        [make_status("a", 0)],
        make_builtin=lambda: make_served_source(id="project-index", builtin=True),
    )
    parts = [_Recorder(name, calls) for name in ("store", "checker", "converter")]
    checked = _record_checked(monkeypatch)
    # 実行
    reload_changed_sources(
        make_terminal_config(),
        registry=registry,  # pyright: ignore[reportArgumentType]
        store=parts[0],  # pyright: ignore[reportArgumentType]
        checker=parts[1],  # pyright: ignore[reportArgumentType]
        converter=parts[2],  # pyright: ignore[reportArgumentType]
        checks=SourceChecks(),
        snapshots=_Recorder("snapshots", calls),  # pyright: ignore[reportArgumentType]
    )
    # 検証
    assert [part.retained for part in parts] == [[{"a"}]] * 3
    assert checked == [[]]


def test_discard_source_caches_when_loading(
    monkeypatch: pytest.MonkeyPatch,
    make_served_source: Callable[..., ServedSource],
    make_status: Callable[..., SourceStatus],
) -> None:
    """起動の読み込みが終わっていない配信元も残す（正常系）。"""
    # 準備
    calls: list[str] = []
    a = make_served_source(id="a")
    b = make_served_source(id="b")
    statuses = [make_status("a", 0), make_status("b", 1), make_status("c", 2, "loading")]
    builtin = make_served_source(id="project-index", builtin=True)
    registry = _ChangedRegistry(calls, [a, b], [a, b], statuses, make_builtin=lambda: builtin)
    parts = [_Recorder(name, calls) for name in ("store", "checker", "converter")]
    _record_checked(monkeypatch)
    # 実行
    discard_source_caches(
        [b, builtin],
        registry=registry,  # pyright: ignore[reportArgumentType]
        store=parts[0],  # pyright: ignore[reportArgumentType]
        checker=parts[1],  # pyright: ignore[reportArgumentType]
        converter=parts[2],  # pyright: ignore[reportArgumentType]
        checks=SourceChecks(),
        snapshots=_Recorder("snapshots", calls),  # pyright: ignore[reportArgumentType]
    )
    # 検証
    assert [part.retained for part in parts] == [[{"a", "c"}]] * 3


def test_log_source_check_when_common_key_mismatch(
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """型に合わない共通のキーを警告のログに書く（正常系）。"""
    # 準備
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.types import SyncReport
    from project_index.reload import log_source_check

    source = make_served_source(id="sample")
    check = SourceCheck(
        report=SyncReport(
            source_id="sample", mismatched_common_keys=["sample: doc-1: tags（str）"]
        ),
        nav=[],
    )
    # 実行
    with caplog.at_level(logging.WARNING):
        log_source_check(source, check)
    # 検証
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "型に合わない共通のキー" in warnings[0]
    assert "1" in warnings[0]
    assert "sample: doc-1: tags（str）" in warnings[0]


def test_log_source_check_when_sqlite(
    make_served_source: Callable[..., ServedSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite の行の警告を警告のログに書く（正常系）。"""
    # 準備
    from project_index.features.describe.source_checks import SourceCheck
    from project_index.features.documents.types import SyncReport
    from project_index.reload import log_source_check

    source = make_served_source(id="sample")
    check = SourceCheck(
        report=SyncReport(
            source_id="sample",
            sqlite_warnings=[
                "notes_db: data/notes.db を開けません（unable to open database file）"
            ],
        ),
        nav=[],
    )
    # 実行
    with caplog.at_level(logging.WARNING):
        log_source_check(source, check)
    # 検証
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "sample" in warnings[0]
    assert "notes_db" in warnings[0]
    assert "data/notes.db" in warnings[0]
