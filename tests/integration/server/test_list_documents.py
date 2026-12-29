import itertools
import math
import statistics
import threading
import time
from typing import TYPE_CHECKING, cast

from ruamel.yaml import YAML

from project_index.features.describe import source_checks as source_checks_module
from project_index.features.documents import file_cache as file_cache_module
from project_index.features.documents import loader as loader_module
from project_index.features.documents import parse_reader as parse_reader_module
from project_index.features.documents import revision_cache as revision_cache_module
from project_index.features.documents.sync import check_sync
from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.settings.query import load_terminal_config
from project_index.features.sources import row_check as row_check_module
from project_index.features.sources.config_check import validate_source_config
from project_index.features.sources.service import load_source
from project_index.main import build_handlers
from project_index.server.routes import read as route_module
from project_index.shared.narrowing import as_yaml_list
from project_index.shared.settings import load_settings
from project_index.shared.yaml_io import load_yaml
from tests.conftest import dig
from tests.integration.server.conftest import BACKGROUND_WAIT_SEC, FILES_SCHEMA_TEMPLATE

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from project_index.features.access.types import Target
    from project_index.features.documents.parsed import ParsedFileKey
    from project_index.features.documents.store import DocumentStore
    from project_index.features.documents.types import SyncReport
    from project_index.features.sources.config_check import ReadRef
    from project_index.features.sources.types import DocumentTable, ServedSource
    from project_index.shared.errors import Violation
    from project_index.shared.json_types import YamlObject, YamlValue
    from project_index.shared.schema_refs import ReadText
    from tests.integration.server.conftest import LoadingServerEnv, ServerEnv, SourceSpec

DESIGN_SCHEMA = (
    "type: object\n"
    "properties:\n"
    "  id:\n"
    "    type: string\n"
    "  title:\n"
    "    $ref: common.schema.yaml#/$defs/text\n"
)
COMMON_SCHEMA = "$defs:\n  text:\n    type: string\n"
CONFIG = (
    "name: sample\n"
    "default_ref: main\n"
    "documents:\n"
    "  - id: design\n"
    "    paths: [design/*.yaml]\n"
    "    schema: schemas/design.schema.yaml\n"
    "    title: 設計書\n"
    "  - id: notes\n"
    "    paths: [notes/files.yaml]\n"
    "    schema: schemas/files.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)


def main_files() -> dict[str, str]:
    """種類 `design` の YAML 2 件（1 件目だけが `visibility` を持つ）と、管理用の YAML の行の文書 1 件を持つ配信元のファイル一式を返す。"""
    return {
        "project-index.yaml": CONFIG,
        "schemas/design.schema.yaml": DESIGN_SCHEMA,
        "schemas/common.schema.yaml": COMMON_SCHEMA,
        "schemas/files.schema.yaml": FILES_SCHEMA_TEMPLATE.read_text(encoding="utf-8"),
        "design/D-1.yaml": "id: D-1\nname: 設計 1\ndescription: 1 件目\ntags: [a]\ntitle: 最初\nvisibility: internal\n",
        "design/D-2.yaml": "id: D-2\nname: 設計 2\ntitle: 2 件目\n",
        "notes/files.yaml": "files:\n  - path: guide.md\n    name: 手引き\n",
        "notes/guide.md": "# 手引き\n\n本文\n",
    }


def test_normal(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """指定のリビジョンの文書の ID・パス・種類・メタデータを返す（正常系）。"""
    # 準備
    env = make_server(make_source("sample", main_files(), branch="main"))
    # 実行
    response = env.client.get("/sources/sample/docs")
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert body["ref"] == "main"
    assert [(row["kind"], row["path"]) for row in body["documents"]] == [
        ("design", "design/D-1.yaml"),
        ("design", "design/D-2.yaml"),
        ("notes", "notes/files.yaml"),
    ]
    first = body["documents"][0]
    assert first == {
        "id": "D-1",
        "path": "design/D-1.yaml",
        "kind": "design",
        "kindTitle": "設計書",
        "name": "設計 1",
        "description": "1 件目",
        "tags": ["a"],
        "visibility": "internal",
        "bodyPath": None,
        "version": first["version"],
        "value": None,
        "commonKeys": None,
        "excluded": False,
    }
    assert isinstance(first["version"], str)
    assert first["version"]
    assert body["documents"][2]["bodyPath"] == "notes/guide.md"
    # visibility を持たない文書は null
    assert body["documents"][1]["visibility"] is None
    # 種類の表示名は行の title、title を持たない行の文書は null
    assert [row["kindTitle"] for row in body["documents"]] == ["設計書", "設計書", None]


def test_normal_when_values_requested(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """`values` を指したときだけ、各文書の値を返す（正常系）。"""
    # 準備
    env = make_server(make_source("sample", main_files(), branch="main"))
    # 実行
    response = env.client.get("/sources/sample/docs", params={"values": "true"})
    first = env.client.get("/sources/sample/docs/design/D-1.yaml")
    row = env.client.get("/sources/sample/docs/notes/guide.md")
    # 検証
    documents = response.json()["documents"]
    assert response.status_code == 200
    assert documents[0]["value"] == first.json()["value"]
    assert documents[0]["value"]["title"] == "最初"
    assert documents[2]["value"] == row.json()["value"]
    assert documents[2]["value"] == {"path": "guide.md", "name": "手引き"}


def test_normal_when_common_keys_requested(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """`common_keys` を指したときだけ、各文書の共通のキーを返す（正常系）。"""
    # 準備（種類 design の行に、name を title から・related を links から取る対応と alias_type を持たせる）
    files = main_files()
    files["project-index.yaml"] = CONFIG.replace(
        "    schema: schemas/design.schema.yaml\n",
        "    schema: schemas/design.schema.yaml\n"
        "    metadata:\n"
        "      name: title\n"
        "      related: links\n"
        "    alias_type: term\n",
    )
    files["design/D-1.yaml"] += "links:\n  - to: D-2\n"
    env = make_server(make_source("sample", files, branch="main"))
    # 実行
    response = env.client.get("/sources/sample/docs", params={"common_keys": "true"})
    omitted = env.client.get("/sources/sample/docs")
    # 検証
    documents = response.json()["documents"]
    assert response.status_code == 200
    common_keys = documents[0]["commonKeys"]
    assert common_keys["name"] == "最初"
    assert common_keys["related"] == [{"to": "D-2"}]
    assert common_keys["alias_type"] == "term"
    assert common_keys["visibility"] == "internal"
    # 中のキーは METADATA_KEYS の名前のまま（camelCase にしない）で、値の無いキーを持たない
    assert "aliasType" not in common_keys
    assert None not in common_keys.values()
    assert all(row["commonKeys"] is None for row in omitted.json()["documents"])


def test_normal_when_ref_given(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """ref の文書の一覧を返す（正常系）。"""
    # 準備
    source = make_source("sample", main_files(), branch="main")
    parent = run_git(source.folder, "rev-parse", "HEAD").strip()
    commit_all(
        source.folder,
        {
            "design/D-3.yaml": "id: D-3\nname: 設計 3\n",
            "design/D-1.yaml": "id: D-1\nname: 設計 1\ndescription: 1 件目\ntags: [a]\ntitle: 変えた\n",
        },
        "docs: 追加",
    )
    env = make_server(source)
    # 実行
    response = env.client.get("/sources/sample/docs", params={"ref": parent})
    latest = env.client.get("/sources/sample/docs")
    # 検証
    old = {row["path"]: row["version"] for row in response.json()["documents"]}
    new = {row["path"]: row["version"] for row in latest.json()["documents"]}
    assert response.status_code == 200
    assert "design/D-3.yaml" not in old
    assert "design/D-1.yaml" in old
    assert old["design/D-2.yaml"] == new["design/D-2.yaml"]
    assert old["design/D-1.yaml"] != new["design/D-1.yaml"]


def test_error_when_not_found(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """無い配信元・配信していない配信元・解決できないリビジョンを断る（異常系）。"""
    # 準備
    env = make_server(make_source("sample", main_files(), branch="main"))
    # 実行
    unknown = env.client.get("/sources/unknown/docs")
    no_ref = env.client.get("/sources/sample/docs", params={"ref": "no-such-branch"})
    # 検証
    assert unknown.status_code == 404
    assert unknown.json()["missing"] == "source"
    assert no_ref.status_code == 404
    assert no_ref.json()["missing"] == "ref"
    assert "no-such-branch" in no_ref.json()["detail"]


def test_normal_when_revision_export_times_out(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    time_out_archive: Callable[..., list[str]],
) -> None:
    """文書の一覧はリビジョンを書き出さずに commit の blob を読み込むため、書き出しが上限を超える commit でも一覧を返す（正常系）。"""
    # 準備
    source = make_source("sample", main_files(), branch="main")
    parent = run_git(source.folder, "rev-parse", "HEAD").strip()
    commit_all(source.folder, {"design/D-3.yaml": "id: D-3\nname: 設計 3\n"}, "docs: 追加")
    failed = time_out_archive(commits={parent})
    env = make_server(source)
    env.wait_background()
    # 実行
    response = env.client.get("/sources/sample/docs", params={"ref": parent})
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert [(row["kind"], row["path"]) for row in body["documents"]] == [
        ("design", "design/D-1.yaml"),
        ("design", "design/D-2.yaml"),
        ("notes", "notes/files.yaml"),
    ]
    assert failed == []
    assert list((env.state_dir / "snapshots").glob(f"*/{parent}")) == []


def test_normal_when_disk_storage(
    make_local_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """disk の配信元は ref を無視して登録したフォルダの文書を返す（正常系）。"""
    # 準備
    company = make_local_source()
    run_git(company.folder, "branch", "master")
    env = make_server(company)
    # 実行
    response = env.client.get("/sources/company/docs", params={"ref": "master"})
    # 検証
    body = response.json()
    assert response.status_code == 200
    assert body["ref"] == ""
    assert [(row["path"], row["bodyPath"]) for row in body["documents"]] == [
        ("files.local.yaml", "src/app.py")
    ]


# 文書の一覧の応答を返させる合図を出すまでに、応答の最中に裏の処理が進む件数
HELD_RECORDS = 100
# 応答の最中に裏の処理が HELD_RECORDS 件進むのを待つ上限（計測の最大 5.39 秒の 10 倍を切り上げた値）
HELD_RECORDS_WAIT_SEC = 60
# 合図の後に残す裏の処理の、休まずに進めた場合の秒数
AFTER_SIGNAL_SEC = 1.0
# 応答の最中に裏の処理が 1 件進む間隔の、合図の後に対する比の下限
# （1 件の時間の 9 倍休むため約 10 倍になる。計測では、休む場合が 10.33 以上、休まない場合が 5.36 以下）
MIN_INTERVAL_RATIO = 8
# 1 件あたりの時間を測る配信元の文書の数
CALIBRATION_COUNT = 200
# 裏の検査のスレッドの名前
CHECK_THREAD = "project-index-source-checks"


def large_files(count: int) -> dict[str, str]:
    """種類 `design` の YAML を `count` 件持つ配信元のファイル一式を返す。"""
    files = {
        "project-index.yaml": (
            "name: large\n"
            "documents:\n"
            "  - id: design\n"
            "    paths: [design/*.yaml]\n"
            "    schema: schemas/design.schema.yaml\n"
        ),
        "schemas/design.schema.yaml": DESIGN_SCHEMA,
        "schemas/common.schema.yaml": COMMON_SCHEMA,
    }
    for number in range(count):
        files[f"design/D-{number}.yaml"] = (
            f"id: D-{number}\nname: 設計 {number}\ntags: [a, b]\ntitle: {number} 件目\n"
        )
    return files


def _check_seconds_per_file(
    make_source: Callable[..., SourceSpec], write_settings: Callable[..., Path]
) -> float:
    """休まない検査の、同じ形の文書 1 件あたりの秒数を測る。"""
    spec = make_source("calibration", large_files(CALIBRATION_COUNT), git=False)
    terminal = load_terminal_config(
        write_settings(spec, name="calibration.yaml"), settings=load_settings()
    )
    handlers = build_handlers(terminal, load_settings())
    handlers.registry.load(terminal)
    [source] = handlers.registry.served()
    # 要求のスレッドで流すため、関所は休まない
    started = time.perf_counter()
    check_sync(handlers.store, source)
    return (time.perf_counter() - started) / CALIBRATION_COUNT


def _wait_exported(env: ServerEnv) -> None:
    """裏のリビジョンの書き出しが済むまで待つ（裏の検査は待たない）。"""
    deadline = time.monotonic() + BACKGROUND_WAIT_SEC
    while env.handlers.snapshots.exporting and time.monotonic() < deadline:
        time.sleep(0.01)


def _wait_held_records(records: list[float], held_from: float) -> bool:
    """応答の最中の記録が `HELD_RECORDS` 件に達するまで待ち、上限までに達したかを返す。"""
    deadline = time.monotonic() + HELD_RECORDS_WAIT_SEC
    while time.monotonic() < deadline:
        # 記録は裏のスレッドが追加するため、コピーして数える
        if sum(at >= held_from for at in list(records)) >= HELD_RECORDS:
            return True
        time.sleep(0.01)
    return False


def _median_interval(times: list[float]) -> float:
    """記録した時刻の、隣り合う間隔の中央値を求める。"""
    return statistics.median(later - earlier for earlier, later in itertools.pairwise(times))


def test_normal_when_background_check_running(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    write_settings: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """応答の最中は、裏の検査が休みを挟んで進む（正常系）。"""
    # 準備
    per_file = _check_seconds_per_file(make_source, write_settings)
    # 合図までに読み込む分を除いても、休まずに約 1 秒かかる分が残る件数
    count = math.ceil(AFTER_SIGNAL_SEC / per_file) + HELD_RECORDS
    large = make_source("large", large_files(count), git=False)
    entered = threading.Event()
    release = threading.Event()
    reads: list[float] = []
    real_list_documents = route_module.list_documents
    real_parse_text = parse_reader_module.parse_text

    def held_list_documents(target: Target, **kwargs: object) -> object:
        # sample の一覧だけを、合図まで応答の最中に保つ
        if target.source.id == "sample":
            entered.set()
            release.wait(timeout=BACKGROUND_WAIT_SEC)
        return cast("Callable[..., object]", real_list_documents)(target, **kwargs)

    def delayed_check_sync(store: DocumentStore, source: ServedSource) -> SyncReport:
        # large の裏の検査は、sample の一覧が応答の最中になるまで始めない
        if source.id == "large":
            entered.wait(timeout=BACKGROUND_WAIT_SEC)
        return check_sync(store, source)

    def recorded_parse_text(
        text: str, key: ParsedFileKey, *args: object, **kwargs: object
    ) -> object:
        # 裏の検査が large の文書のファイルを解析した時刻を記録する
        if threading.current_thread().name == CHECK_THREAD and key.source_id == "large":
            reads.append(time.perf_counter())
        return cast("Callable[..., object]", real_parse_text)(text, key, *args, **kwargs)

    monkeypatch.setattr(route_module, "list_documents", held_list_documents)
    monkeypatch.setattr(source_checks_module, "check_sync", delayed_check_sync)
    monkeypatch.setattr(parse_reader_module, "parse_text", recorded_parse_text)
    # large を先に並べ、起動の直後の裏の検査で先に検査させる
    env = make_server(large, make_source("sample", main_files(), branch="main"))
    # sample の default_ref の裏の書き出しを済ませ、応答の最中に休むのを裏の検査だけにする
    _wait_exported(env)
    responses: list[tuple[int, YamlValue]] = []

    def list_docs() -> None:
        response = env.client.get("/sources/sample/docs")
        responses.append((response.status_code, response.json()))

    request = threading.Thread(target=list_docs)
    # 実行
    request.start()
    reached = entered.wait(timeout=BACKGROUND_WAIT_SEC)
    held_from = time.perf_counter()
    progressed = _wait_held_records(reads, held_from)
    released_at = time.perf_counter()
    release.set()
    request.join(timeout=BACKGROUND_WAIT_SEC)
    env.wait_background()
    # 検証
    held = [at for at in reads if held_from <= at <= released_at]
    after = [at for at in reads if at > released_at]
    checked = env.handlers.checks.get("large")
    # 休まない検査の結果（要求のスレッドで流すため、関所は休まない）
    [served] = [source for source in env.handlers.registry.served() if source.id == "large"]
    unpaused = check_sync(env.handlers.store, served)
    assert reached
    assert [status for status, _ in responses] == [200]
    assert len(reads) == count
    # 応答の最中も止まらずに進み、合図の後も検査が続いた
    assert progressed, (
        f"応答の最中に進んだ件数が {len(held)} 件で、"
        f"{HELD_RECORDS_WAIT_SEC} 秒以内に {HELD_RECORDS} 件に達しなかった"
    )
    assert after
    assert _median_interval(held) >= MIN_INTERVAL_RATIO * _median_interval(after)
    assert checked is not None
    assert checked.report == unpaused


# 行の読み込みで、large の文書の行のスキーマを指すパス
LARGE_ROW_SCHEMA = "schemas/large.schema.yaml"
# 1 行あたりの時間を測る配信元の文書の行の数
CALIBRATION_ROWS = 200


def many_rows_files(rows: int) -> dict[str, str]:
    """文書の種類の行を `rows` 個持つ配信元 large のファイル一式を返す。"""
    config = "name: large\ndocuments:\n" + "".join(
        f"  - id: kind-{number}\n"
        f"    paths: [kind-{number}/*.yaml]\n"
        f"    schema: {LARGE_ROW_SCHEMA}\n"
        for number in range(rows)
    )
    return {
        "project-index.yaml": config,
        LARGE_ROW_SCHEMA: "title: large\ntype: object\n",
    }


def _validation_seconds_per_row(tmp_path: Path, write_files: Callable[..., None]) -> float:
    """休まない配信元の設定の検証の、文書の行 1 つあたりの秒数を測る。"""
    root = tmp_path / "row-calibration"
    files = many_rows_files(CALIBRATION_ROWS)
    write_files(root, files)
    value = cast("YamlObject", load_yaml(files["project-index.yaml"]))
    started = time.perf_counter()
    validate_source_config(value, root=root, exclusion_check=search_exclude_violations)
    return (time.perf_counter() - started) / CALIBRATION_ROWS


def test_normal_when_other_sources_loading(
    tmp_path: Path,
    write_files: Callable[..., None],
    make_source: Callable[..., SourceSpec],
    make_loading_server: Callable[..., LoadingServerEnv],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """応答の最中は、要求が指さない配信元の行の読み込みが休みを挟んで進む（正常系）。"""
    # 準備
    per_row = _validation_seconds_per_row(tmp_path, write_files)
    # 合図までに進む分を除いても、休まずに約 1 秒かかる分が残る行の数
    rows = math.ceil(AFTER_SIGNAL_SEC / per_row) + HELD_RECORDS
    large = make_source("large", many_rows_files(rows), git=False)
    sample = make_source("sample", main_files(), branch="main")
    entered = threading.Event()
    release = threading.Event()
    checks: list[float] = []
    real_list_documents = route_module.list_documents
    real_schema_violation = row_check_module._schema_violation

    def held_list_documents(target: Target, **kwargs: object) -> object:
        # sample の一覧だけを、合図まで応答の最中に保つ
        if target.source.id == "sample":
            entered.set()
            release.wait(timeout=BACKGROUND_WAIT_SEC)
        return cast("Callable[..., object]", real_list_documents)(target, **kwargs)

    def recorded_schema_violation(
        read_text: ReadText, read_ref: ReadRef, index: int, value: object
    ) -> Violation | None:
        # large の文書の行ごとのスキーマの検証を実行した時刻を記録する
        if value == LARGE_ROW_SCHEMA:
            checks.append(time.perf_counter())
        return real_schema_violation(read_text, read_ref, index, value)

    monkeypatch.setattr(route_module, "list_documents", held_list_documents)
    monkeypatch.setattr(row_check_module, "_schema_violation", recorded_schema_violation)
    # large を先に並べ、large の読み込みだけを止めて起動する
    loading = make_loading_server(large, sample, blocked=("large",))
    env = loading.env
    responses: list[tuple[int, YamlValue]] = []

    def list_docs() -> None:
        response = env.client.get("/sources/sample/docs")
        responses.append((response.status_code, response.json()))

    request = threading.Thread(target=list_docs)
    # 実行
    request.start()
    reached = entered.wait(timeout=BACKGROUND_WAIT_SEC)
    held_from = time.perf_counter()
    # large の読み込みは、sample の一覧が応答の最中になってから始める
    loading.release.set()
    progressed = _wait_held_records(checks, held_from)
    released_at = time.perf_counter()
    release.set()
    request.join(timeout=BACKGROUND_WAIT_SEC)
    loading.thread.join(timeout=BACKGROUND_WAIT_SEC)
    # 検証
    held = [at for at in checks if held_from <= at <= released_at]
    after = [at for at in checks if at > released_at]
    [served] = [source for source in env.handlers.registry.served() if source.id == "large"]
    entry = load_terminal_config(env.settings_path, settings=load_settings()).sources[0]
    # 休まずに読み込んだときの配信元（関所を渡さないので休まない）
    unpaused, _ = load_source(entry, index=0, exclusion_check=search_exclude_violations)
    assert reached
    assert [status for status, _ in responses] == [200]
    assert [dig(row, "kind") for row in as_yaml_list(dig(responses[0][1], "documents"))] == [
        "design",
        "design",
        "notes",
    ]
    # 応答の最中も止まらずに進み、合図の後も読み込みが続いた
    assert progressed, (
        f"応答の最中に進んだ件数が {len(held)} 件で、"
        f"{HELD_RECORDS_WAIT_SEC} 秒以内に {HELD_RECORDS} 件に達しなかった"
    )
    assert after
    assert _median_interval(held) >= MIN_INTERVAL_RATIO * _median_interval(after)
    assert unpaused is not None
    assert served.config == unpaused.config
    assert served.schemas == unpaused.schemas


def test_normal_when_same_commit_listed_twice(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同じ commit の 2 回目は、ファイルと文書の行のパターンの照合をやり直さない（正常系）。"""
    # 準備
    source = make_source("sample", main_files(), branch="main")
    env = make_server(source)
    # 裏の検査と書き出しを済ませ、数える照合を要求の分だけにする
    env.wait_background()
    calls: list[str] = []
    real_collect_files = loader_module.collect_files

    def counted_collect_files(root: Path, table: DocumentTable, **kwargs: object) -> object:
        calls.append(table.id)
        return cast("Callable[..., object]", real_collect_files)(root, table, **kwargs)

    for module in (file_cache_module, revision_cache_module):
        monkeypatch.setattr(module, "collect_files", counted_collect_files)
    first = env.client.get("/sources/sample/docs", params={"values": "true"})
    calls.clear()
    # 実行
    second = env.client.get("/sources/sample/docs", params={"values": "true"})
    second_calls = list(calls)
    commit_all(source.folder, {"design/D-3.yaml": "id: D-3\nname: 設計 3\n"}, "docs: 追加")
    after_commit = env.client.get("/sources/sample/docs", params={"values": "true"})
    # 検証
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["documents"] == first.json()["documents"]
    assert second_calls == []
    assert after_commit.status_code == 200
    assert [row["path"] for row in after_commit.json()["documents"]] == [
        "design/D-1.yaml",
        "design/D-2.yaml",
        "design/D-3.yaml",
        "notes/files.yaml",
    ]


def test_normal_when_yaml_unreadable_by_c(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """C の読み込みで読めない YAML も、pure で読み直して同じ値で返す（正常系）。"""
    # 準備
    files = main_files()
    files["notes/files.yaml"] = (
        "files:\n  - path: guide.md\n    name: 手引き\n    tags: [scope:a, topic:b]\n"
    )
    env = make_server(make_source("sample", files, branch="main"))
    pure = cast("YamlObject", YAML(typ="safe", pure=True).load(files["notes/files.yaml"]))
    # 実行
    response = env.client.get("/sources/sample/docs", params={"values": "true"})
    # 検証
    documents = response.json()["documents"]
    assert response.status_code == 200
    assert documents[2]["tags"] == ["scope:a", "topic:b"]
    assert dig(documents, 2, "value") == dig(pure, "files", 0)


ASSETS_ROW = (
    "  - id: assets\n"
    "    paths: [assets/*.yaml]\n"
    "    schema: schemas/sample.schema.yaml\n"
    "    metadata: {status: state}\n"
    "    search_exclude: {field: status, op: eq, values: [inactive]}\n"
)


def test_normal_when_search_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """行の search_exclude に該当する文書も一覧に含め、該当する文書に excluded: true を付けて返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(ASSETS_ROW),
            "assets/a1.yaml": "id: a1\nname: 素材 1\nstate: active\n",
            "assets/a2.yaml": "id: a2\nname: 素材 2\nstate: inactive\n",
        }
    )
    env = make_server(make_source("sample", files))
    # 実行
    response = env.client.get("/sources/sample/docs")
    # 検証
    documents = response.json()["documents"]
    excluded = {row["id"]: row["excluded"] for row in documents}
    assert response.status_code == 200
    assert excluded["a1"] is False
    assert excluded["a2"] is True
    assert [row["id"] for row in documents if row["excluded"]] == ["a2"]


def test_error_when_source_loading(
    make_source: Callable[..., SourceSpec], make_loading_server: Callable[..., LoadingServerEnv]
) -> None:
    """配信元の読み込みが待ちの上限までに終了しなければ、503 を返却する（異常系）。"""
    # 準備
    loading = make_loading_server(
        make_source("sample"), settings_extra="timeouts: {source_load_sec: 1}\n"
    )
    client = loading.env.client
    # 実行
    first = client.get("/sources/sample/docs")
    loading.finish()
    second = client.get("/sources/sample/docs")
    # 検証
    assert first.status_code == 503
    assert first.headers["content-type"].startswith("application/problem+json")
    assert (
        "配信元 sample を読み込み中です（上限 1 秒・設定のキー timeouts.source_load_sec）"
        in first.text
    )
    assert second.status_code == 200
