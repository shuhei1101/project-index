from __future__ import annotations

import dataclasses
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from project_index.features.validation.check_slots import CheckSlots

from project_index.features.documents.store import DocumentStore
from project_index.features.history.snapshot import SnapshotStore
from project_index.features.sources.types import (
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.features.validation import service as service_module
from project_index.features.validation.markdown import MarkdownCheck
from project_index.features.validation.service import DocumentChecker
from project_index.shared.child_process import ScriptResult, ScriptTimeoutError
from project_index.shared.deadline import Deadline
from project_index.shared.errors import WriteDeadlineExceededError
from tests.conftest import load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target
    from project_index.features.documents.types import Document
    from project_index.features.validation.service import ScriptStamps
    from project_index.shared.json_types import YamlObject


SCHEMA: YamlObject = {"type": "object", "required": ["name"]}

FILES_SCHEMA_TEMPLATE = Path(__file__).parents[5] / "templates" / "files.schema.yaml"


def _script(violations: list[object], exit_code: int = 0) -> list[str]:
    """決めた違反の JSON を出して終わるコマンドを返す。"""
    code = f"import json, sys; print(json.dumps({violations!r})); sys.exit({exit_code})"
    return [sys.executable, "-c", code]


def _checker(schema: YamlObject) -> DocumentChecker:
    """決めたスキーマを返す文書のストアの偽物で、文書の検査を作る。"""

    def fixed_schema(target: object, kind: str) -> YamlObject:
        return schema

    store = SimpleNamespace(schema=fixed_schema, row_schema=fixed_schema)
    return DocumentChecker(store, timeout_sec=10)  # pyright: ignore[reportArgumentType]


@pytest.fixture
def make_checked_target(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """検査の行を持つ配信元の読み書きの場所を作る関数を返す。"""

    def _make(
        validators: list[ScriptEntry],
        *,
        row_validators: list[str],
        **config_overrides: object,
    ) -> Target:
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        table = DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            validators=row_validators,
        )
        config = make_source_config(documents=[table], validators=validators, **config_overrides)
        return make_target(make_served_source(root=root, config=config))

    return _make


def test_document_checker_check(
    make_checked_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """検査の順とまとめ（正常系）。"""
    # 準備
    target = make_checked_target(
        [ScriptEntry(id="v", run=_script([{"path": "x", "rule": "bad"}]), on=["write"])],
        row_validators=["v"],
    )
    document = make_document(
        data={"id": "doc-1"},
        metadata={"id": "doc-1", "related": [{"to": "a", "type": "blocks"}]},
    )
    # 実行
    result = _checker(SCHEMA).check(target, document, on="write")
    # 検証
    assert [violation.path for violation in result] == ["$", "related[0].type", "x"]


def test_document_checker_check_when_on_read(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """通す時点とキャッシュ（正常系）。"""
    # 準備
    calls: list[list[str]] = []
    real = service_module.run_script_at

    def counting(run: Sequence[str], **kwargs: object) -> object:
        calls.append(list(run))
        return cast("Callable[..., object]", real)(run, **kwargs)

    monkeypatch.setattr(service_module, "run_script_at", counting)
    read_run = _script([])
    target = make_checked_target(
        [
            ScriptEntry(id="on-read", run=read_run, on=["read"]),
            ScriptEntry(id="on-write", run=_script([{"rule": "write only"}]), on=["write"]),
        ],
        row_validators=["on-read", "on-write"],
    )
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(target, document, on="read")
    checker.check(target, document, on="read")
    # 検証
    assert calls == [read_run]


def test_document_checker_check_when_script_fails(
    make_checked_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """検査が動かない（正常系）。"""
    # 準備
    target = make_checked_target(
        [ScriptEntry(id="v", run=[sys.executable, "-c", "import sys; sys.exit(1)"], on=["write"])],
        row_validators=["v"],
    )
    # 実行
    result = _checker({}).check(target, make_document(), on="write")
    # 検証
    assert len(result) == 1
    assert "検査を実行できませんでした" in result[0].rule


def test_document_checker_check_when_new(
    make_checked_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """新しい文書の ID（正常系）。"""
    # 準備
    target = make_checked_target([], row_validators=[], ids_format="{kind}-{slug}")
    document = make_document(id="X", metadata={"id": "X"})
    checker = _checker({})
    # 実行
    for_new = checker.check(target, document, on="write", new=True)
    for_existing = checker.check(target, document, on="write", new=False)
    # 検証
    assert [violation.path for violation in for_new] == ["id"]
    assert for_existing == []


def test_document_checker_check_when_new_path_id(
    make_checked_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """ID がパスの新規の文書は ids.format を確かめない（正常系）。"""
    # 準備
    target = make_checked_target([], row_validators=[], ids_format="{kind}-{slug}")
    document = make_document(id="chars/c1/definition.yaml", metadata={})
    checker = _checker({})
    # 実行
    violations = checker.check(target, document, on="write", new=True)
    # 検証
    assert violations == []


def test_document_checker_check_when_records(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """records の行の要素に 1 行のスキーマを当てる（正常系）。"""
    # 準備
    root = tmp_path / "ws"
    root.mkdir()
    table = DocumentTable(
        id="notes",
        paths=["notes/files.yaml"],
        schema_path="schemas/files.schema.yaml",
        records="files",
        body_file="path",
    )
    files_schema = load_yaml(FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"))
    source = make_served_source(
        root=root,
        config=make_source_config(documents=[table]),
        schemas={"notes": files_schema},
    )
    document = make_document(
        id="notes/a",
        kind="notes",
        path="notes/files.yaml",
        record_index=0,
        data={"path": "a.md"},
        body="# A\n",
        body_path="notes/a.md",
        metadata={"id": "notes/a", "name": "a"},
    )
    checker = DocumentChecker(DocumentStore(SnapshotStore(tmp_path / "snapshots")), timeout_sec=10)
    # 実行
    result = checker.check(make_target(source), document, on="read")
    # 検証
    assert result == []


MARKDOWN_SCHEMA: YamlObject = {
    "type": "object",
    "properties": {"body": {"type": "string", "contentMediaType": "text/markdown"}},
}


def test_document_checker_check_markdown(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """変えた値だけを点検に渡す（正常系）。"""
    # 準備
    target = make_checked_target([], row_validators=[])
    calls: list[tuple[dict[str, str], Path]] = []

    def _fake(values: dict[str, str], **kwargs: object) -> MarkdownCheck:
        calls.append((dict(values), cast("Path", kwargs["cwd"])))
        return MarkdownCheck(violations=[], unchecked=[])

    monkeypatch.setattr(service_module, "check_markdown_values", _fake)
    document = make_document(data={"body": "b"})
    # 実行
    _checker(MARKDOWN_SCHEMA).check_markdown(target, document, previous={"body": "a"})
    # 検証
    assert calls == [({"body": "b"}, target.base)]


def test_document_checker_check_markdown_when_unchanged(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Markdown の値を変えない（正常系）。"""
    # 準備
    target = make_checked_target([], row_validators=[])
    calls: list[object] = []

    def record(*args: object, **kwargs: object) -> None:
        calls.append(args)

    monkeypatch.setattr(service_module, "check_markdown_values", record)
    document = make_document(data={"body": "a"})
    # 実行
    result = _checker(MARKDOWN_SCHEMA).check_markdown(target, document, previous={"body": "a"})
    # 検証
    assert result == MarkdownCheck(violations=[], unchecked=[])
    assert calls == []


class _Clock:
    """テストが進める時計。"""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_document_checker_check_when_deadline_capped(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期限までの残りの時間でスクリプトを止める（異常系）。"""
    # 準備
    clock = _Clock(0)
    received: list[object] = []

    def stopping(run: Sequence[str], **kwargs: object) -> ScriptResult:
        received.append((kwargs["timeout_sec"], kwargs["limit_key"]))
        clock.now = 3
        raise ScriptTimeoutError(
            list(run), "制限時間（2 秒）を超えたため、スクリプトを止めました。"
        )

    monkeypatch.setattr(service_module, "run_script_at", stopping)
    target = make_checked_target(
        [ScriptEntry(id="v", run=_script([]), on=["write"])], row_validators=["v"]
    )
    checker = DocumentChecker(_checker({}).store, timeout_sec=30)
    deadline = Deadline(
        limit_sec=2, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=clock
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        checker.check(target, make_document(), on="write", deadline=deadline)
    assert received == [(2, "timeouts.docs_mcp_write_deadline_sec")]


def test_document_checker_check_when_deadline_passed(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期限を過ぎた後はスクリプトを動かさない（異常系）。"""
    # 準備
    calls: list[object] = []

    def counting(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(run)
        raise AssertionError

    monkeypatch.setattr(service_module, "run_script_at", counting)
    target = make_checked_target(
        [ScriptEntry(id="v", run=_script([]), on=["write"])], row_validators=["v"]
    )
    deadline = Deadline(
        limit_sec=0, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=_Clock(0)
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        _checker({}).check(target, make_document(), on="write", deadline=deadline)
    assert calls == []


def test_document_checker_check_when_script_timed_out(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`timeouts.script_sec` で止めたスクリプトは違反（正常系）。"""
    # 準備
    clock = _Clock(0)

    def stopping(run: Sequence[str], **kwargs: object) -> ScriptResult:
        clock.now = 1
        raise ScriptTimeoutError(
            list(run), "制限時間（1 秒）を超えたため、スクリプトを止めました。"
        )

    monkeypatch.setattr(service_module, "run_script_at", stopping)
    target = make_checked_target(
        [ScriptEntry(id="v", run=_script([]), on=["write"])], row_validators=["v"]
    )
    checker = DocumentChecker(_checker({}).store, timeout_sec=1)
    deadline = Deadline(
        limit_sec=30, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=clock
    )
    # 実行
    result = checker.check(target, make_document(), on="write", deadline=deadline)
    # 検証
    assert len(result) == 1
    assert (
        result[0].rule
        == "v: 検査を実行できませんでした（制限時間（1 秒）を超えたため、スクリプトを止めました。）"
    )


def _count_runs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """スクリプトの実行を、呼ばれた `run` を記録して違反なしを返す偽物にする。"""
    calls: list[list[str]] = []

    def counting(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="[]", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", counting)
    return calls


def _read_source(
    root: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    run: list[str],
    **overrides: object,
) -> ServedSource:
    """`on: [read]` の検査 `check` を行 `rules` に持つ配信中の配信元を作る。"""
    table = DocumentTable(
        id="rules",
        paths=["rules/*.yaml"],
        schema_path="schemas/rule.schema.yaml",
        validators=["check"],
    )
    config = make_source_config(
        documents=[table], validators=[ScriptEntry(id="check", run=run, on=["read"])]
    )
    return make_served_source(root=root, config=config, **overrides)


def test_document_checker_retain_sources(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """残す配信元の結果は使い回し、ほかは再び検査する（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    root.mkdir()
    # `run` の引数で、どちらの配信元の検査かを見分ける
    targets = {
        name: make_target(
            _read_source(root, make_source_config, make_served_source, [name], id=name)
        )
        for name in ("a", "b")
    }
    checker = _checker({})
    documents = {name: make_document(source_id=name) for name in targets}
    for name, target in targets.items():
        checker.check(target, documents[name], on="read")
    # 実行
    checker.retain_sources({"a"})
    for name, target in targets.items():
        checker.check(target, documents[name], on="read")
    # 検証
    assert calls == [["a"], ["b"], ["b"]]


def test_document_checker_check_when_validator_entry_changed(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """検査の行を変えると動かし直す（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    root.mkdir()
    first = make_target(
        _read_source(root, make_source_config, make_served_source, ["python3", "a.py"])
    )
    second = make_target(
        _read_source(root, make_source_config, make_served_source, ["python3", "b.py"])
    )
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(first, document, on="read")
    checker.check(second, document, on="read")
    checker.check(first, document, on="read")
    # 検証
    assert calls == [["python3", "a.py"], ["python3", "b.py"]]


def test_document_checker_check_when_script_file_changed(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーのスクリプトを書き換えると動かし直す（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    script = root / "scripts" / "check.py"
    helper = root / "scripts" / "lib" / "util.py"
    helper.parent.mkdir(parents=True)
    script.write_text("a\n", encoding="utf-8")
    helper.write_text("x\n", encoding="utf-8")
    source = _read_source(
        root, make_source_config, make_served_source, ["python3", "scripts/check.py"]
    )
    target = make_target(source, worktree=root)
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(target, document, on="read")
    checker.check(target, document, on="read")
    # 書き換えは大きさを変え、更新時刻の粒度によらず状態が変わるようにする
    script.write_text("aa\n", encoding="utf-8")
    checker.check(target, document, on="read")
    helper.write_text("xx\n", encoding="utf-8")
    checker.check(target, document, on="read")
    cache = root / "scripts" / "__pycache__" / "check.cpython.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"pyc")
    checker.check(target, document, on="read")
    # 検証
    assert len(calls) == 3


def test_document_checker_check_when_worktree_and_main_clone(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーとクローン本体のキャッシュを分ける（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check.py").write_text("a\n", encoding="utf-8")
    source = _read_source(
        root,
        make_source_config,
        make_served_source,
        ["python3", "scripts/check.py"],
        main_root=root,
        config_commit="a",
    )
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(make_target(source, worktree=root), document, on="read")
    checker.check(make_target(source), document, on="read")
    # 検証
    assert len(calls) == 2


def test_document_checker_check_when_config_commit_changed(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """クローン本体のスクリプトを取り出す commit が進むと動かし直す（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    root.mkdir()
    run = ["python3", "scripts/check.py"]
    before = _read_source(
        root, make_source_config, make_served_source, run, main_root=root, config_commit="a"
    )
    after = dataclasses.replace(before, config_commit="b")
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(make_target(before), document, on="read")
    checker.check(make_target(before), document, on="read")
    checker.check(make_target(after), document, on="read")
    # 検証
    assert len(calls) == 2


def test_document_checker_check_when_script_folder_ignored(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git が無視するファイルの書き換えでは動かし直さない（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    (root / "scripts" / "node_modules").mkdir(parents=True)
    (root / ".gitignore").write_text("scripts/node_modules/\n", encoding="utf-8")
    (root / "scripts" / "check.py").write_text("a\n", encoding="utf-8")
    ignored = root / "scripts" / "node_modules" / "a.js"
    ignored.write_text("x\n", encoding="utf-8")
    run_git(root, "init", "-b", "develop")
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", "init")
    source = _read_source(
        root,
        make_source_config,
        make_served_source,
        ["python3", "scripts/check.py"],
        is_git=True,
        repo_root=root,
    )
    target = make_target(source, worktree=root)
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(target, document, on="read")
    ignored.write_text("xxx\n", encoding="utf-8")
    checker.check(target, document, on="read")
    (root / "scripts" / "new.py").write_text("b\n", encoding="utf-8")
    checker.check(target, document, on="read")
    # 検証
    assert len(calls) == 2


def test_document_checker_check_when_script_folder_has_broken_link(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """状態を取れないファイルがあってもキーを作れる（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check.py").write_text("a\n", encoding="utf-8")
    (root / "scripts" / "broken.py").symlink_to(root / "scripts" / "missing.py")
    source = _read_source(
        root, make_source_config, make_served_source, ["python3", "scripts/check.py"]
    )
    target = make_target(source, worktree=root)
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(target, document, on="read")
    checker.check(target, document, on="read")
    # 検証
    assert len(calls) == 1


def test_document_checker_check_when_stamps_shared(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 回の要求の中でスクリプトの状態を使い回す（正常系）。"""
    # 準備
    _count_runs(monkeypatch)
    stamp_calls: list[Path] = []
    real = service_module.script_stamp

    def counting(base: Path, run: Sequence[str], **kwargs: object) -> object:
        stamp_calls.append(base)
        return cast("Callable[..., object]", real)(base, run, **kwargs)

    monkeypatch.setattr(service_module, "script_stamp", counting)
    root = tmp_path / "ws"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check.py").write_text("a\n", encoding="utf-8")
    source = _read_source(
        root, make_source_config, make_served_source, ["python3", "scripts/check.py"]
    )
    target = make_target(source, worktree=root)
    checker = _checker({})
    stamps: ScriptStamps = {}
    # 実行
    checker.check(target, make_document(id="doc-1"), on="read", stamps=stamps)
    checker.check(target, make_document(id="doc-2", version="aaaaaa"), on="read", stamps=stamps)
    # 検証
    assert len(stamp_calls) == 1


def test_document_checker_check_when_script_outside_repository(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
    run_git: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git のリポジトリの外のスクリプトを指す `run` でもキーを作れる（正常系）。"""
    # 準備
    calls = _count_runs(monkeypatch)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "README.md").write_text("ws\n", encoding="utf-8")
    run_git(root, "init", "-b", "develop")
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", "init")
    shared = tmp_path / "shared" / "check.py"
    shared.parent.mkdir()
    shared.write_text("a\n", encoding="utf-8")
    source = _read_source(
        root,
        make_source_config,
        make_served_source,
        ["python3", "../shared/check.py"],
        is_git=True,
        repo_root=root,
    )
    target = make_target(source, worktree=root)
    checker = _checker({})
    document = make_document()
    # 実行
    checker.check(target, document, on="read")
    shared.write_text("aa\n", encoding="utf-8")
    checker.check(target, document, on="read")
    # 検証
    assert len(calls) == 2


# check_delete


def test_document_checker_check_delete(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除の時点の検査だけを環境変数つきで実行する（正常系）。"""
    # 準備
    calls: list[tuple[list[str], object]] = []

    def recording(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append((list(run), kwargs.get("env")))
        return ScriptResult(stdout="[]", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", recording)
    target = make_checked_target(
        [
            ScriptEntry(id="d", run=["delete-check"], on=["delete"]),
            ScriptEntry(id="w", run=["write-check"], on=["write"]),
        ],
        row_validators=["d", "w"],
    )
    # 実行
    violations = _checker({}).check_delete(target, make_document(), delete_ids=["a", "b"])
    # 検証
    assert violations == []
    assert calls == [
        (
            ["delete-check"],
            {"PROJECT_INDEX_VALIDATE_ON": "delete", "PROJECT_INDEX_DELETE_IDS": "a\nb"},
        )
    ]


def test_document_checker_check_delete_when_violation(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """検査の違反を返却する（正常系）。"""
    # 準備
    violation = {"path": "$", "rule": "参照されています", "fix": "参照元も消す"}
    target = make_checked_target(
        [ScriptEntry(id="d", run=_script([violation]), on=["delete"])], row_validators=["d"]
    )
    # 実行
    violations = _checker({}).check_delete(target, make_document(), delete_ids=["a"])
    # 検証
    assert [(v.path, v.rule) for v in violations] == [("$", "d: 参照されています")]


def test_document_checker_check_delete_when_deadline_passed(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期限を過ぎた後は動かさない（異常系）。"""
    # 準備
    calls: list[object] = []

    def counting(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(run)
        raise AssertionError

    monkeypatch.setattr(service_module, "run_script_at", counting)
    target = make_checked_target(
        [ScriptEntry(id="d", run=_script([]), on=["delete"])], row_validators=["d"]
    )
    deadline = Deadline(
        limit_sec=0, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=_Clock(0)
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        _checker({}).check_delete(target, make_document(), delete_ids=["a"], deadline=deadline)
    assert calls == []


# まとめての入力（input: documents）


def _recording_runs(monkeypatch: pytest.MonkeyPatch, stdout: str = "[]") -> list[dict[str, object]]:
    """スクリプトの実行を、受けた `run`・`stdin`・`env` を記録して `stdout` を出す偽物にする。"""
    calls: list[dict[str, object]] = []

    def recording(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append({"run": list(run), "stdin": kwargs.get("stdin"), "env": kwargs.get("env")})
        return ScriptResult(stdout=stdout, stderr="")

    monkeypatch.setattr(service_module, "run_script_at", recording)
    return calls


def test_document_checker_check_when_defer_batch(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """まとめての入力の行を後に回す（正常系）。"""
    # 準備
    calls = _recording_runs(monkeypatch)
    target = make_checked_target(
        [
            ScriptEntry(id="batch", run=["batch-check"], on=["write"], input="documents"),
            ScriptEntry(id="single", run=["single-check"], on=["write"]),
        ],
        row_validators=["batch", "single"],
    )
    # 実行
    _checker({}).check(target, make_document(), on="write", defer_batch=True)
    # 検証
    assert [call["run"] for call in calls] == [["single-check"]]


def test_document_checker_check_when_batch_on_read(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """読み取りの時点は要素 1 件の配列で起動する（正常系）。"""
    # 準備
    calls = _recording_runs(monkeypatch, stdout='[{"index": 0, "rule": "NG"}]')
    target = make_checked_target(
        [ScriptEntry(id="batch", run=["batch-check"], on=["read"], input="documents")],
        row_validators=["batch"],
    )
    checker = _checker({})
    document = make_document()
    # 実行
    first = checker.check(target, document, on="read")
    second = checker.check(target, document, on="read")
    # 検証
    assert len(calls) == 1
    assert json.loads(cast("str", calls[0]["stdin"])) == [
        {"id": document.id, "kind": document.kind, "body": document.body}
    ]
    assert [violation.rule for violation in first] == ["batch: NG"]
    assert [violation.rule for violation in second] == ["batch: NG"]


@pytest.fixture
def make_batch_target(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """`batch` の検査を持つ 2 つの種類（`rules`・`docs`）の配信元の読み書きの場所を作る関数を返す。"""

    def _make(entry: ScriptEntry) -> Target:
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        tables = [
            DocumentTable(
                id=kind,
                paths=[f"{kind}/*.yaml"],
                schema_path=f"schemas/{kind}.schema.yaml",
                validators=[entry.id],
            )
            for kind in ("rules", "docs")
        ]
        config = make_source_config(documents=tables, validators=[entry])
        return make_target(make_served_source(root=root, config=config))

    return _make


def test_document_checker_check_batch(
    make_batch_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """行ごとに 1 回だけ起動する（正常系）。"""
    # 準備
    calls = _recording_runs(monkeypatch)
    target = make_batch_target(
        ScriptEntry(id="batch", run=["batch-check"], on=["write"], input="documents")
    )
    documents = [
        make_document(id="a", kind="rules", body="id: a\n"),
        make_document(id="b", kind="docs", body="id: b\n"),
        make_document(id="c", kind="rules", body="id: c\n"),
    ]
    # 実行
    result = _checker({}).check_batch(target, documents, on="write")
    # 検証
    assert len(calls) == 1
    assert json.loads(cast("str", calls[0]["stdin"])) == [
        {"id": "a", "kind": "rules", "body": "id: a\n"},
        {"id": "b", "kind": "docs", "body": "id: b\n"},
        {"id": "c", "kind": "rules", "body": "id: c\n"},
    ]
    assert result == [[], [], []]


def test_document_checker_check_batch_when_violation(
    make_batch_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """`index` の文書の違反にする（正常系）。"""
    # 準備
    target = make_batch_target(
        ScriptEntry(
            id="batch", run=_script([{"index": 1, "rule": "NG"}]), on=["write"], input="documents"
        )
    )
    documents = [make_document(id=doc_id) for doc_id in ("a", "b", "c")]
    # 実行
    result = _checker({}).check_batch(target, documents, on="write")
    # 検証
    assert result[0] == []
    assert result[2] == []
    assert [violation.rule for violation in result[1]] == ["batch: NG"]


def test_document_checker_check_batch_when_script_fails(
    make_batch_target: Callable[..., Target], make_document: Callable[..., Document]
) -> None:
    """起動できない検査は全ての文書の違反（正常系）。"""
    # 準備
    target = make_batch_target(
        ScriptEntry(id="batch", run=_script([], exit_code=1), on=["write"], input="documents")
    )
    documents = [make_document(id=doc_id) for doc_id in ("a", "b")]
    # 実行
    result = _checker({}).check_batch(target, documents, on="write")
    # 検証
    assert len(result) == 2
    for violations in result:
        assert len(violations) == 1
        assert "検査を実行できませんでした" in violations[0].rule


def test_document_checker_check_batch_when_delete(
    make_batch_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除の時点は環境変数を指定する（正常系）。"""
    # 準備
    calls = _recording_runs(monkeypatch)
    target = make_batch_target(
        ScriptEntry(id="batch", run=["batch-check"], on=["delete"], input="documents")
    )
    documents = [make_document(id=doc_id) for doc_id in ("a", "b")]
    # 実行
    result = _checker({}).check_batch(target, documents, on="delete", delete_ids=["a", "b"])
    # 検証
    assert result == [[], []]
    assert len(calls) == 1
    assert calls[0]["env"] == {
        "PROJECT_INDEX_VALIDATE_ON": "delete",
        "PROJECT_INDEX_DELETE_IDS": "a\nb",
    }


def test_document_checker_check_batch_when_deadline_passed(
    make_batch_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期限を過ぎた後は動かさない（異常系）。"""
    # 準備
    calls: list[object] = []

    def counting(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(run)
        raise AssertionError

    monkeypatch.setattr(service_module, "run_script_at", counting)
    target = make_batch_target(
        ScriptEntry(id="batch", run=_script([]), on=["write"], input="documents")
    )
    deadline = Deadline(
        limit_sec=0, key="timeouts.docs_mcp_write_deadline_sec", started=0, clock=_Clock(0)
    )
    # 実行・検証
    with pytest.raises(WriteDeadlineExceededError, match="書き込みの期限"):
        _checker({}).check_batch(target, [make_document()], on="write", deadline=deadline)
    assert calls == []


_RENAMED_ENV_SCRIPT = (
    "import json, os; "
    "print(json.dumps([{'index': 0, 'rule': "
    "repr(os.environ.get('PROJECT_INDEX_RENAMED_IDS'))}]))"
)


@pytest.mark.parametrize(
    ("renamed_ids", "expected"),
    [
        pytest.param(["a", "b"], "batch: 'a\\nb'", id="renamed"),
        pytest.param([], "batch: None", id="empty"),
    ],
)
def test_document_checker_check_batch_when_renamed(
    make_batch_target: Callable[..., Target],
    make_document: Callable[..., Document],
    renamed_ids: list[str],
    expected: str,
) -> None:
    """改名前の ID を環境変数で指定する（正常系）。"""
    # 準備
    target = make_batch_target(
        ScriptEntry(
            id="batch",
            run=[sys.executable, "-c", _RENAMED_ENV_SCRIPT],
            on=["write"],
            input="documents",
        )
    )
    # 実行
    result = _checker({}).check_batch(
        target, [make_document()], on="write", renamed_ids=renamed_ids
    )
    # 検証
    assert [violation.rule for violation in result[0]] == [expected]


def test_document_checker_check_rules(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """スクリプトを起動せずに違反をまとめる（正常系）。"""
    # 準備
    calls: list[object] = []

    def fake(run: Sequence[str], **_kwargs: object) -> ScriptResult:
        calls.append(run)
        return ScriptResult(stdout="[]", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake)
    target = make_checked_target(
        [ScriptEntry(id="v", run=["v"], on=["write"])], row_validators=["v"]
    )
    document = make_document(
        data={"id": "doc-1"},
        metadata={"id": "doc-1", "related": [{"to": "a", "type": "blocks"}]},
    )
    # 実行
    result = _checker(SCHEMA).check_rules(target, document)
    # 検証
    assert [violation.path for violation in result] == ["$", "related[0].type"]
    assert calls == []


def test_document_checker_run_validator_when_slot_shared(
    make_checked_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """書き込みの検査・まとめての検査・mdmark の点検が、同じ枠を使用する（正常系）。"""
    # 準備
    lock = threading.Lock()
    running: list[int] = []
    counts: list[int] = []

    def occupy() -> None:
        with lock:
            running.append(1)
            counts.append(len(running))
        time.sleep(0.03)
        with lock:
            running.pop()

    def fake_script(_run: Sequence[str], **_kwargs: object) -> ScriptResult:
        occupy()
        return ScriptResult(stdout="[]", stderr="")

    def fake_markdown(*_args: object, **_kwargs: object) -> MarkdownCheck:
        occupy()
        return MarkdownCheck(violations=[], unchecked=[])

    monkeypatch.setattr(service_module, "run_script_at", fake_script)
    monkeypatch.setattr(service_module, "check_markdown_values", fake_markdown)
    checker = _checker(
        {"properties": {"name": {"type": "string", "contentMediaType": "text/markdown"}}}
    )
    checker.slots = CheckSlots(1)
    target = make_checked_target(
        [
            ScriptEntry(id="single", run=["single"], on=["write"]),
            ScriptEntry(id="batch", run=["batch"], on=["write"], input="documents"),
        ],
        row_validators=["single", "batch"],
    )
    document = make_document()
    deadline = Deadline(
        limit_sec=30, started=time.monotonic(), key="timeouts.docs_mcp_write_deadline_sec"
    )
    # 実行
    with ThreadPoolExecutor(3) as pool:
        futures = [
            pool.submit(checker.run_validator, target, document, "single", deadline),
            pool.submit(checker.check_batch, target, [document], on="write", deadline=deadline),
            pool.submit(checker.check_markdown, target, document, previous=None, deadline=deadline),
        ]
    # 検証
    assert [future.exception() for future in futures] == [None, None, None]
    assert counts == [1, 1, 1]
