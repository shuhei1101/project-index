import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from project_index.features.convert import service as service_module
from project_index.features.convert.service import ConvertService
from project_index.features.documents.types import Document, LoadResult
from project_index.features.sources.types import (
    DocumentTable,
    ScriptEntry,
    ServedSource,
    SourceConfig,
)
from project_index.shared.child_process import ScriptResult
from project_index.shared.errors import ConverterNotDefinedError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from project_index.features.access.types import Target
    from project_index.shared.json_types import YamlObject


def _service(tmp_path: Path, schema: YamlObject, timeout_sec: float = 10) -> ConvertService:
    """決めたスキーマを返す文書のストアの偽物で、変換を作る。"""

    def fixed_schema(target: object, kind: str) -> YamlObject:
        return schema

    def empty_load(target: object) -> LoadResult:
        return LoadResult()

    store = SimpleNamespace(schema=fixed_schema, row_schema=fixed_schema, load=empty_load)
    return ConvertService(tmp_path / "converted", store, timeout_sec)  # pyright: ignore[reportArgumentType]


@pytest.fixture
def make_converted_target(
    tmp_path: Path,
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Callable[..., Target]:
    """変換の設定を持つ文書の行の読み書きの場所を作る関数を返す。"""

    def _make(
        *, body_file: bool = False, converter: str | None = None, converters: list[ScriptEntry]
    ) -> Target:
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        table = DocumentTable(
            id="rules",
            paths=["rules/*.yaml"],
            schema_path="schemas/rule.schema.yaml",
            converter=converter,
            records="files" if body_file else None,
            body_file="path" if body_file else None,
        )
        config = make_source_config(documents=[table], converters=converters)
        return make_target(make_served_source(root=root, config=config))

    return _make


def test_convert_service_convert_when_converter_not_defined(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """converters[] を指さない種類を断る（異常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(converter=None, converters=[])
    service = _service(tmp_path, {})
    document = make_document()
    # 実行・検証
    with pytest.raises(ConverterNotDefinedError, match="converters"):
        service.convert(target, document)
    assert calls == []


def test_convert_service_convert_when_converter(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """スクリプトで変換し、2 回目はキャッシュを使う（正常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    document = make_document()
    # 実行
    first = service.convert(target, document)
    second = service.convert(target, document)
    # 検証
    assert first.markdown.startswith("# 変換した")
    assert second.markdown.startswith("# 変換した")
    assert len(calls) == 1


def test_convert_service_convert_when_cache_disabled(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cache: false の変換は毎回スクリプトを動かし、キャッシュに保存しない（正常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c",
        converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"], cache=False)],
    )
    service = _service(tmp_path, {})
    document = make_document()
    # 実行
    first = service.convert(target, document)
    second = service.convert(target, document)
    # 検証
    assert first.markdown.startswith("# 変換した")
    assert second.markdown.startswith("# 変換した")
    assert len(calls) == 2
    assert list((tmp_path / "converted").glob("**/*.*")) == []


def test_convert_service_convert_when_project_index_updated(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """project-index のバージョンが変わったら変換し直す（正常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    document = make_document()
    # 実行
    monkeypatch.setattr(service_module, "RUNNING_VERSION", "0.1.0", raising=False)
    service.convert(target, document)
    monkeypatch.setattr(service_module, "RUNNING_VERSION", "0.2.0", raising=False)
    service.convert(target, document)
    # 検証
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("commit", "expected"),
    [
        pytest.param(
            "0123456789abcdef0123456789abcdef01234567",
            {"PROJECT_INDEX_COMMIT": "0123456789abcdef0123456789abcdef01234567"},
            id="commit",
        ),
        pytest.param(None, {"PROJECT_INDEX_COMMIT": None}, id="no_commit"),
    ],
)
def test_convert_service_convert_when_commit(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
    commit: str | None,
    expected: dict[str, str | None],
) -> None:
    """参照している commit を環境変数で指定する（正常系）。"""
    # 準備
    envs: list[object] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        envs.append(kwargs.get("env"))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = replace(
        make_converted_target(
            converter="c",
            converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"], cache=False)],
        ),
        commit=commit,
    )
    # 実行
    _service(tmp_path, {}).convert(target, make_document())
    # 検証
    assert envs == [expected]


def test_convert_service_convert_when_timeout(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """制限時間を超える（異常系）。"""
    # 準備
    run = [sys.executable, "-c", "import time; time.sleep(5)"]
    target = make_converted_target(converter="c", converters=[ScriptEntry(id="c", run=run)])
    # 実行
    result = _service(tmp_path, {}, timeout_sec=1).convert(target, make_document())
    # 検証
    assert result.failure is not None
    assert result.failure.reason == "timeout"
    assert result.failure.script == " ".join(run)
    assert "1" in result.failure.detail


def test_convert_service_convert_when_default_ref(
    tmp_path: Path,
    git_repo: Callable[..., Path],
    run_git: Callable[..., str],
    commit_all: Callable[..., str],
    make_source_config: Callable[..., SourceConfig],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """`default_ref` のスクリプトで変換する（正常系）。"""
    # 準備
    root = git_repo({"scripts/c.py": 'print("# develop")\n'})
    develop = run_git(root, "rev-parse", "HEAD").strip()
    run_git(root, "checkout", "-b", "master")
    commit_all(root, {"scripts/c.py": 'print("# master")\n'})
    table = DocumentTable(
        id="rules", paths=["rules/*.yaml"], schema_path="schemas/rule.schema.yaml", converter="c"
    )
    config = make_source_config(
        documents=[table],
        converters=[ScriptEntry(id="c", run=[sys.executable, "scripts/c.py"])],
    )
    source = make_served_source(
        root=root,
        config=config,
        is_git=True,
        repo_root=root,
        main_root=root,
        config_commit=develop,
    )
    target = make_target(source, ref=develop, access="read")
    # 実行
    result = _service(tmp_path, {}).convert(target, make_document())
    # 検証
    assert result.failure is None
    assert result.markdown.strip() == "# develop"


def test_convert_service_convert_when_script_changed(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
) -> None:
    """スクリプトのファイルを書き換えたら、書き換えた後のスクリプトで再び変換する（正常系）。"""
    # 準備
    target = make_converted_target(
        converter="c",
        converters=[ScriptEntry(id="c", run=[sys.executable, "scripts/convert.py"])],
    )
    script = target.config_base / "scripts" / "convert.py"
    script.parent.mkdir(parents=True)
    script.write_text('print("# v1")\n', encoding="utf-8")
    os.utime(script, ns=(1_000_000_000, 1_000_000_000))
    service = _service(tmp_path, {})
    document = make_document()
    first = service.convert(target, document)
    second = service.convert(target, document)
    script.write_text('print("# v2")\n', encoding="utf-8")
    os.utime(script, ns=(2_000_000_000, 2_000_000_000))
    # 実行
    third = service.convert(target, document)
    # 検証
    assert first.markdown.strip() == "# v1"
    assert second.markdown.strip() == "# v1"
    assert third.markdown.strip() == "# v2"


def test_convert_service_convert_when_config_commit_changed(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """スクリプトを取り出す commit が変わったら、その commit のスクリプトで再び変換する（正常系）。"""
    # 準備
    ats: list[object] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        ats.append(kwargs.get("at"))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    base = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    root = base.source.root
    first = replace(
        base,
        source=replace(
            base.source,
            is_git=True,
            repo_root=root,
            main_root=root,
            config_commit="1111111111111111111111111111111111111111",
        ),
    )
    second = replace(
        first,
        source=replace(first.source, config_commit="2222222222222222222222222222222222222222"),
    )
    service = _service(tmp_path, {})
    document = make_document()
    # 実行
    service.convert(first, document)
    service.convert(first, document)
    service.convert(second, document)
    # 検証
    assert ats == [
        (root, "1111111111111111111111111111111111111111"),
        (root, "2222222222222222222222222222222222222222"),
    ]


def test_convert_service_convert_when_over_keep(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """キャッシュが上限を超えたら、使用した順の古いものから削除する（正常系）。"""

    # 準備
    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    monkeypatch.setattr(service_module, "CONVERT_CACHE_KEEP", 2)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    cache_dir = tmp_path / "converted"
    document_a = make_document(id="doc-a", version="aaaaaa")
    document_b = make_document(id="doc-b", version="bbbbbb")
    document_c = make_document(id="doc-c", version="cccccc")
    service.convert(target, document_a)
    [a_file] = cache_dir.glob("*.md")
    service.convert(target, document_b)
    [b_file] = set(cache_dir.glob("*.md")) - {a_file}
    os.utime(a_file, ns=(1_000_000_000, 1_000_000_000))
    os.utime(b_file, ns=(2_000_000_000, 2_000_000_000))
    service.convert(target, document_a)
    # 実行
    service.convert(target, document_c)
    # 検証
    assert a_file.exists()
    assert not b_file.exists()
    assert len(list(cache_dir.glob("*.md"))) == 2


def test_convert_service_clear(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """キャッシュのファイルを削除し、次の変換でスクリプトを実行する（正常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    document = make_document()
    service.convert(target, document)
    # 実行
    service.clear()
    files_after_clear = list((tmp_path / "converted").glob("**/*.*"))
    service.convert(target, document)
    # 検証
    assert files_after_clear == []
    assert len(calls) == 2


def test_convert_service_convert_when_cleared_before_read(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """キャッシュを読み込む直前に削除されても、変換し直して返却する（正常系）。"""
    # 準備
    calls: list[list[str]] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        calls.append(list(run))
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    document = make_document()
    service.convert(target, document)
    real = Path.read_text

    def interrupting(self: Path, encoding: str | None = None) -> str:
        service.clear()
        return real(self, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", interrupting)
    # 実行
    result = service.convert(target, document)
    # 検証
    assert result.markdown.startswith("# 変換した")
    assert len(calls) == 2


def test_convert_service_convert_when_cleared_while_saving(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """キャッシュの保存中に全てのキャッシュを削除しても、変換の結果を返却する（正常系）。"""
    # 準備
    cleared: list[bool] = []

    def fake_run_script(run: Sequence[str], **kwargs: object) -> ScriptResult:
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    service = _service(tmp_path, {})
    real = os.replace

    def interrupting(source: Path, destination: Path) -> None:
        service.clear()
        cleared.append(True)
        real(source, destination)

    monkeypatch.setattr(os, "replace", interrupting)
    # 実行
    result = service.convert(target, make_document())
    # 検証
    assert result.markdown.startswith("# 変換した")
    assert cleared == [True]


def test_convert_service_retain_sources(
    tmp_path: Path,
    make_converted_target: Callable[..., Target],
    make_document: Callable[..., Document],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """残す配信元の結果は使い回し、ほかは再び変換する（正常系）。"""
    # 準備
    calls: list[str] = []

    def fake_run_script(run: Sequence[str], *, stdin: str, **kwargs: object) -> ScriptResult:
        calls.append(stdin)
        return ScriptResult(stdout="# 変換した\n", stderr="")

    monkeypatch.setattr(service_module, "run_script_at", fake_run_script)
    target = make_converted_target(
        converter="c", converters=[ScriptEntry(id="c", run=["python3", "scripts/c.py"])]
    )
    targets = {name: replace(target, source=replace(target.source, id=name)) for name in ("a", "b")}
    # スクリプトの標準入力（本文）で、どちらの配信元の変換かを見分ける
    documents = {name: make_document(source_id=name, body=name) for name in targets}
    cache_dir = tmp_path / "converted"
    _service(tmp_path, {}).convert(targets["a"], documents["a"])
    [kept] = cache_dir.iterdir()
    _service(tmp_path, {}).convert(targets["b"], documents["b"])
    saving = cache_dir / f".{kept.name}.x.tmp"
    saving.write_text("", encoding="utf-8")
    (cache_dir / "0123456789abcdef.md").write_text("", encoding="utf-8")
    service = _service(tmp_path, {})
    # 実行
    service.retain_sources({"a"})
    remaining = set(cache_dir.iterdir())
    for name, document in documents.items():
        service.convert(targets[name], document)
    # 検証
    assert remaining == {kept, saving}
    assert sorted(calls) == ["a", "b", "b"]


# 本文の `body` と、`x-heading: 処理の流れ` の `flow` を持つスキーマ
LINK_SCHEMA = {
    "properties": {
        "name": {"type": "string"},
        "body": {"type": "string", "title": "本文"},
        "flow": {"type": "string", "x-heading": "処理の流れ"},
    }
}
