from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from httpx2 import Response

    from tests.integration.server.conftest import ServerEnv, SourceSpec


def _source(
    make_source: Callable[..., SourceSpec], sample_file_set: Callable[..., dict[str, str]]
) -> SourceSpec:
    """文書 2 の本文だけが語「ページング」を、語を含まない行を 2 行ずつ挟んだ 4 行に持つ sample を作る。"""
    description = "\n".join(
        [
            "  一覧のページングは先頭から",
            "  件数は 20",
            "  上限は 100",
            "  検索のページングも同じ",
            "  並びはパスの順",
            "  空のときは 0 件",
            "  ページングの位置は保存しない",
            "  前へ戻れる",
            "  先頭へ戻れる",
            "  ページングの既定は 1 ページ目",
        ]
    )
    files = sample_file_set(
        **{"docs/doc-2.yaml": f"id: doc-2\nname: 文書 2\ndescription: |-\n{description}\n"}
    )
    return make_source("sample", files)


def _found_ids(response: Response) -> set[str]:
    """検索の結果の文書の ID を集める。"""
    items = cast("list[dict[str, str]]", response.json()["items"])
    return {item["id"] for item in items}


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """語を含む文書だけを一致した箇所つきで返す（正常系）。"""
    # 準備
    env = make_server(_source(make_source, sample_file_set))
    # 実行
    found = env.client.get("/sources/sample/search", params={"q": "ページング"})
    body = found.json()
    opened = env.client.get(f"/sources/sample/docs/{body['items'][0]['path']}")
    by_id = env.client.get(
        f"/sources/sample/docs/{body['items'][0]['filePath']}",
        params={"id": body["items"][0]["id"]},
    )
    # 検証
    assert found.status_code == 200
    assert body["totalCount"] == 1
    assert [item["path"] for item in body["items"]] == ["docs/doc-2"]
    assert len(body["items"][0]["snippets"]) == 3
    assert any("ページング" in snippet for snippet in body["items"][0]["snippets"])
    assert body["items"][0]["matchCount"] == 4
    assert opened.status_code == 200
    assert opened.json()["path"] == "docs/doc-2.yaml"
    assert body["items"][0]["id"] == "doc-2"
    assert body["items"][0]["filePath"] == "docs/doc-2.yaml"
    assert by_id.status_code == 200
    assert by_id.json()["metadata"]["id"] == "doc-2"


def test_error_when_query_invalid(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """空の語と長すぎる語を断る（異常系）。"""
    # 準備
    env = make_server(_source(make_source, sample_file_set))
    # 実行
    empty = env.client.get("/sources/sample/search", params={"q": ""})
    long = env.client.get("/sources/sample/search", params={"q": "x" * 201})
    # 検証
    assert empty.status_code == 400
    assert empty.json()["errors"][0]["path"] == "q"
    assert "at least 1 character" in empty.json()["errors"][0]["reason"]
    assert long.status_code == 400
    assert long.json()["errors"][0]["path"] == "q"
    assert "at most 200 characters" in long.json()["errors"][0]["reason"]


def test_error_when_not_found(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
) -> None:
    """無い配信元・解決できないリビジョンを断る（異常系）。"""
    # 準備
    env = make_server(_source(make_source, sample_file_set))
    # 実行
    unknown = env.client.get("/sources/unknown/search", params={"q": "a"})
    no_ref = env.client.get("/sources/sample/search", params={"q": "a", "ref": "no-such-branch"})
    # 検証
    assert unknown.status_code == 404
    assert "配信元" in unknown.json()["detail"]
    assert "unknown" in unknown.json()["detail"]
    assert no_ref.status_code == 404
    assert "no-such-branch" in no_ref.json()["detail"]


def test_normal_when_revision_export_times_out(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    commit_all: Callable[..., str],
    run_git: Callable[..., str],
    time_out_archive: Callable[..., list[str]],
) -> None:
    """書き出しが上限を超える commit でも、書き出さずに検索の結果を返却する（正常系）。"""
    # 準備
    source = _source(make_source, sample_file_set)
    parent = run_git(source.folder, "rev-parse", "HEAD").strip()
    commit_all(source.folder, {"docs/doc-3.yaml": "id: doc-3\nname: ページング 3\n"}, "docs: 追加")
    failed = time_out_archive(commits={parent})
    env = make_server(source)
    env.wait_background()
    # 実行
    latest = env.client.get("/sources/sample/search", params={"q": "ページング"})
    response = env.client.get("/sources/sample/search", params={"q": "ページング", "ref": parent})
    # 検証
    latest_ids = _found_ids(latest)
    parent_ids = _found_ids(response)
    assert response.status_code == 200
    assert "doc-3" in latest_ids
    assert parent_ids
    assert parent_ids == latest_ids - {"doc-3"}
    assert failed == []
    assert list((env.state_dir / "snapshots").glob(f"*/{parent}")) == []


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
    """行の search_exclude に該当する文書を既定の結果から除き、include_excluded=true のときだけ該当する文書の excluded を true にして返却する（正常系）。"""
    # 準備
    files = sample_file_set(
        **{
            "project-index.yaml": sample_config_text(ASSETS_ROW),
            "assets/a1.yaml": "id: a1\nname: 素材 1\nstate: active\ndescription: 夕焼けの背景\n",
            "assets/a2.yaml": "id: a2\nname: 素材 2\nstate: inactive\ndescription: 夕焼けの古い背景\n",
        }
    )
    env = make_server(make_source("sample", files))
    # 実行
    default = env.client.get("/sources/sample/search", params={"q": "夕焼け"}).json()
    included = env.client.get(
        "/sources/sample/search", params={"q": "夕焼け", "include_excluded": "true"}
    ).json()
    # 検証
    assert default["totalCount"] == 1
    assert [item["id"] for item in default["items"]] == ["a1"]
    assert default["excludedCount"] == 1
    assert included["totalCount"] == 2
    assert [(item["id"], item["excluded"]) for item in included["items"]] == [
        ("a1", False),
        ("a2", True),
    ]
    assert [item["matchCount"] for item in included["items"]] == [1, 1]
    assert included["excludedCount"] == 0
