from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, cast

from project_index.shared.hashing import content_hash
from project_index.shared.narrowing import as_yaml_list
from tests.conftest import contents, dig, objects, strings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from tests.integration.server.conftest import DirectCommitSource, ServerEnv, SourceSpec

BROKEN_CONFIG = "name: broken\ndocuments:\n  - id: sample\n    schema: schemas/sample.schema.yaml\n"
INSTRUCTIONS = "この配信元の文書は、まず概要を読んでから個別の文書を開く。"
OUTSIDE_LINE = "作業範囲の外（参考）"
OUTSIDE_LOG = "作業範囲の外を読んだ"
OUTSIDE_HINT = "outside_scope: true"
OTHER_DESCRIPTION = "別のリポジトリの設計書"
WARNINGS_LINE = "注意:"
MEMO_WARNING = "memo: どの文書にも該当しない関連が 1 件"
OMITTED_NOTE_HEAD = "ほかの配信元 1 件の注意を省きました。"
DETAIL_NOTE = "1 件ごとの詳細は warnings: full、件数の内訳は check_project で確認できます"
# 書き込みの後の裏の検査を待つ上限の秒数
RECHECK_WAIT_SEC = 10
SAMPLE_WHEN = ("規約を確かめるとき", "設計書を書く前")
OTHER_WHEN = ("別のリポジトリの設計を確かめるとき", "別のリポジトリの API を呼ぶとき")
# 裏の確認の後の反映を待つ上限の秒数と、問い合わせ直す間隔
REFRESH_WAIT_SEC = 60
REFRESH_POLL_SEC = 0.5


def _when_line(*lines: str) -> str:
    """配信元の設定の `when` の行を作る。"""
    return "when:\n" + "".join(f"  - {line}\n" for line in lines)


def test_normal(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """引数なしで、今の作業場所から使える配信元の一覧を返す（正常系）。"""
    # 準備
    config = sample_config_text(_when_line(*SAMPLE_WHEN))
    sample = make_source("sample", sample_file_set(**{"project-index.yaml": config}))
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    other = make_source("other")
    env = make_server(sample, notes, other)
    # 実行
    result = env.call("describe", cwd=str(sample.folder))
    as_json = env.call("describe", cwd=str(sample.folder), format="json")
    # 検証
    assert f"| {'<br>'.join(SAMPLE_WHEN)} |" in result.text
    assert "| notes | read |  |  |" in result.text
    assert [item.get("when") for item in objects(dig(as_json.data, "sources"))] == [
        list(SAMPLE_WHEN),
        None,
    ]
    assert not result.is_error
    assert result.text.startswith(f"作業場所: {sample.folder}")
    assert "sample のクローン本体" in result.text.splitlines()[0]
    assert "| sample | write（作業中） |" in result.text
    assert "| notes | read |" in result.text
    assert "| other |" not in result.text


def test_normal_when_warned(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_sync_file_set: Callable[..., dict[str, str]],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """引数なしで、使える配信元の一覧に続けて、作業中の配信元の注意を配信元ごとに 1 行へまとめた行と配信元によらない注意を返し、`warnings` で注意の量を切り替える（正常系）。"""
    # 準備
    sample = make_source("sample", sample_sync_file_set(1))
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    other = make_source("other")
    old = make_source(
        "old",
        sample_file_set(**{"project-index.yaml": sample_config_text(name="old", version="0")}),
        scope_read=[sample.folder],
    )
    broken = make_source(
        "broken", {"project-index.yaml": BROKEN_CONFIG}, scope_read=[sample.folder]
    )
    env = make_server(sample, notes, other, old, broken)
    _wait_checked(env)
    cwd = str(sample.folder)
    # 実行
    summary = env.call("describe", cwd=cwd)
    summary_json = env.call("describe", cwd=cwd, format="json")
    full = env.call("describe", cwd=cwd, warnings="full")
    full_json = env.call("describe", cwd=cwd, warnings="full", format="json")
    quiet = env.call("describe", cwd=cwd, warnings="none")
    quiet_json = env.call("describe", cwd=cwd, warnings="none", format="json")
    # 検証
    lines = summary.text.splitlines()
    notes_at = lines.index(WARNINGS_LINE)
    warnings = [line for line in lines[notes_at + 1 :] if line.startswith("- ")]
    assert not summary.is_error
    assert notes_at > lines.index(next(line for line in lines if line.startswith("| sample |")))
    assert "- sample: 管理用の YAML に無いファイル 1" in warnings
    assert any(
        line.startswith("- broken: 配信していません") and "documents[0].paths" in line
        for line in warnings
    )
    assert not [line for line in warnings if line.startswith("- old: ")]
    assert lines[-1].startswith(OMITTED_NOTE_HEAD)
    assert "warnings: full" in lines[-1]
    assert "check_project" in lines[-1]
    assert len(as_yaml_list(dig(summary_json.data, "warnings"))) == 2
    assert str(dig(summary_json.data, "warnings_note")).startswith(OMITTED_NOTE_HEAD)
    assert dig(summary_json.data, "warnings_omitted_sources") == 1
    full_lines = full.text.splitlines()
    full_warnings = [
        line for line in full_lines[full_lines.index(WARNINGS_LINE) + 1 :] if line.startswith("- ")
    ]
    assert any(
        line.startswith("- sample: 管理用の YAML に無いファイルが 1 件") for line in full_warnings
    )
    assert any(
        line.startswith("- old: 設定のバージョンが古い") and "project-index migrate" in line
        for line in full_warnings
    )
    assert any(
        line.startswith("- broken: 配信していません") and "documents[0].paths" in line
        for line in full_warnings
    )
    assert all("check_project" in line or "project-index migrate" in line for line in full_warnings)
    assert not [line for line in full_lines if line.startswith(OMITTED_NOTE_HEAD)]
    assert len(as_yaml_list(dig(full_json.data, "warnings"))) == 3
    assert "warnings_note" not in full_json.data
    assert WARNINGS_LINE not in quiet.text.splitlines()
    assert "warnings" not in quiet_json.data
    assert "warnings_note" not in quiet_json.data
    assert "warnings_omitted_sources" not in quiet_json.data


def test_normal_when_no_source_available(
    tmp_path: Path,
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
) -> None:
    """どの scope にも当たらない作業場所では、setup の案内と、使える配信元によらない警告を返す（正常系）。"""
    # 準備
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    sample = make_source("sample")
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    other = make_source("other")
    broken = make_source("broken", {"project-index.yaml": BROKEN_CONFIG}, scope_read=[elsewhere])
    env = make_server(sample, notes, other, broken)
    # 実行
    result = env.call("describe", cwd=str(elsewhere))
    as_json = env.call("describe", cwd=str(elsewhere), format="json")
    # 検証
    body = as_json.data
    assert not result.is_error
    assert "| source | 権限 | description |" not in result.text
    assert "/project-index:setup" in result.text
    assert WARNINGS_LINE in result.text.splitlines()
    assert any(
        line.startswith("- broken: 配信していません") and "documents[0].paths" in line
        for line in result.text.splitlines()
    )
    assert "sources" not in body
    assert len(as_yaml_list(dig(body, "warnings"))) == 1
    assert result.text.splitlines()[-1].startswith("- broken: 配信していません")
    assert "warnings_note" not in body
    assert "warnings_omitted_sources" not in body


def test_normal_when_rechecked_after_write(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_doc_text: Callable[..., str],
) -> None:
    """`write_docs` を当てた後に裏で流し直した検査の結果で、引数なしの警告が変わる（正常系）。"""
    # 準備
    sample = make_source("sample")
    doc_1 = sample_doc_text("doc-1", "文書 1", related=[{"to": "doc-9", "type": "references"}])
    memo = make_source(
        "memo",
        sample_file_set(**{"docs/doc-1.yaml": doc_1}),
        git=False,
        scope_read=[sample.folder],
        scope_write=[sample.folder],
    )
    env = make_server(sample, memo)
    cwd = str(sample.folder)
    _wait_checked(env)
    before = env.call("describe", cwd=cwd, warnings="full")
    # 実行
    written = env.call(
        "write_docs",
        cwd=cwd,
        source="memo",
        operations=[
            {
                "op": "update",
                "id": "doc-1",
                "expected_version": content_hash(doc_1),
                "unset": ["related"],
            }
        ],
    )
    # 裏の検査が終わるまで、警告が消えるのを待つ
    deadline = time.monotonic() + RECHECK_WAIT_SEC
    after = env.call("describe", cwd=cwd, warnings="full")
    while MEMO_WARNING in after.text and time.monotonic() < deadline:
        time.sleep(0.1)
        after = env.call("describe", cwd=cwd, warnings="full")
    # 検証
    assert written.data["applied"] is True
    assert MEMO_WARNING in before.text
    assert MEMO_WARNING not in after.text


def test_normal_when_source(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """source で配信元の説明書と種類の一覧を返す（正常系）。"""
    # 準備
    config = sample_config_text(
        "instructions: |-\n  " + INSTRUCTIONS + "\n" + _when_line(*SAMPLE_WHEN)
    )
    sample = make_source("sample", sample_file_set(**{"project-index.yaml": config}))
    plain = make_source("plain", scope_read=[sample.folder])
    env = make_server(sample, plain)
    # 実行
    result = env.call("describe", cwd=str(sample.folder), source="sample")
    as_json = env.call("describe", cwd=str(sample.folder), source="sample", format="json")
    plain_result = env.call("describe", cwd=str(sample.folder), source="plain")
    plain_json = env.call("describe", cwd=str(sample.folder), source="plain", format="json")
    # 検証
    lines = result.text.splitlines()
    assert INSTRUCTIONS in result.text
    assert "| sample |" in result.text
    assert lines.index("使う場面:") < lines.index(INSTRUCTIONS)
    assert [f"- {line}" for line in SAMPLE_WHEN] == [
        line for line in lines if line in {f"- {when}" for when in SAMPLE_WHEN}
    ]
    assert as_json.data["when"] == list(SAMPLE_WHEN)
    assert "使う場面:" not in plain_result.text
    assert "when" not in plain_json.data


def test_normal_when_kind(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """source と kind で種類のスキーマと、共通のキーと列名の対応を返す（正常系）。"""
    # 準備
    extra = (
        "    metadata: {name: title, description: meta.summary}\n"
        "  - id: plain\n"
        "    paths: [plain/*.yaml]\n"
        "    schema: schemas/sample.schema.yaml\n"
    )
    files = sample_file_set(**{"project-index.yaml": sample_config_text(extra)})
    sample = make_source("sample", files)
    env = make_server(sample)
    schema = (sample.folder / "schemas" / "sample.schema.yaml").read_text(encoding="utf-8")
    # 実行
    markdown = env.call("describe", cwd=str(sample.folder), source="sample", kind="sample")
    as_json = env.call(
        "describe", cwd=str(sample.folder), source="sample", kind="sample", format="json"
    )
    plain_markdown = env.call("describe", cwd=str(sample.folder), source="sample", kind="plain")
    plain_json = env.call(
        "describe", cwd=str(sample.folder), source="sample", kind="plain", format="json"
    )
    # 検証
    assert schema.strip() in markdown.text
    assert "| name | title |" in markdown.text
    assert "| description | meta.summary |" in markdown.text
    assert markdown.text.index("| name | title |") < markdown.text.index(schema.strip())
    assert as_json.structured is not None
    assert as_json.structured == as_json.data
    assert dig(as_json.data, "schema", "properties", "name", "type") == "string"
    assert as_json.data["metadata"] == {"name": "title", "description": "meta.summary"}
    assert "共通のキー" not in plain_markdown.text
    assert plain_json.data.get("metadata", {}) == {}


def test_error_when_source_not_readable(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """scope に当たらない配信元の説明を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    other = make_source(
        "other",
        {
            "project-index.yaml": "name: other\ninstructions: 秘密の説明書\n"
            "documents:\n  - id: sample\n    paths: [docs/*.yaml]\n"
            "    schema: schemas/sample.schema.yaml\n",
            "schemas/sample.schema.yaml": "type: object\n",
            "docs/doc-1.yaml": "id: doc-1\n",
        },
    )
    env = make_server(sample, other)
    # 実行
    result = env.call("describe", cwd=str(sample.folder), source="other")
    listed = env.call("describe", cwd=str(sample.folder))
    # 検証
    assert result.is_error
    assert "SourceNotReadableError" in result.text
    assert "other" in result.text
    assert "source_id: sample" in result.text
    assert "access: write" in result.text
    assert "source_id: other" not in result.text
    assert "秘密の説明書" not in result.text
    assert "| sample | write（作業中） |" in listed.text


def test_error_when_source_not_served(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """起動時の検証で外した配信元の説明を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    broken = make_source(
        "broken", {"project-index.yaml": BROKEN_CONFIG}, scope_read=[sample.folder]
    )
    env = make_server(sample, broken)
    # 実行
    result = env.call("describe", cwd=str(sample.folder), source="broken")
    listed = env.call("describe", cwd=str(sample.folder))
    # 検証
    assert result.is_error
    assert "SourceNotServedError" in result.text
    assert "broken" in result.text
    assert "documents[0].paths" in result.text
    assert "| broken |" not in listed.text


def test_error_when_unknown_kind(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """配信元に無い kind を断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    env = make_server(sample)
    # 実行
    result = env.call("describe", cwd=str(sample.folder), source="sample", kind="no-such-kind")
    # 検証
    assert result.is_error
    assert "UnknownKindError" in result.text
    assert "no-such-kind" in result.text
    assert "sample" in result.text


def test_normal_when_document_row_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """行に閉じる違反で除外した行を、`warnings: full` と source だけの呼び出しの警告に返却し、作業中でない配信元の除外した行は既定の注意に出さない（正常系）。"""
    # 準備
    sample = make_source("sample")
    partial = make_source("partial", partial_file_set(), scope_read=[sample.folder])
    env = make_server(sample, partial)
    cwd = str(sample.folder)
    # 実行
    summary = env.call("describe", cwd=cwd)
    listed = env.call("describe", cwd=cwd, warnings="full")
    listed_json = env.call("describe", cwd=cwd, warnings="full", format="json")
    described = env.call("describe", cwd=cwd, source="partial", format="json")
    # 検証
    expected = "partial: documents[1]（specs）を配信から除外しました（documents[1].schema: "
    assert "partial:" not in summary.text
    assert summary.text.splitlines()[-1].startswith(OMITTED_NOTE_HEAD)
    assert WARNINGS_LINE in listed.text
    assert expected in listed.text
    assert [w for w in strings(dig(listed_json.data, "warnings")) if w.startswith(expected)]
    kinds = [dig(kind, "id") for kind in as_yaml_list(dig(described.data, "kinds"))]
    assert "rules" in kinds
    assert "specs" not in kinds
    assert [w for w in strings(dig(described.data, "warnings")) if w.startswith(expected)]


def test_error_when_kind_excluded(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    partial_file_set: Callable[[], dict[str, str]],
) -> None:
    """行に閉じる違反で除外した行の種類を指す kind を、違反したキーのパスと理由を添えて断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    partial = make_source("partial", partial_file_set(), scope_read=[sample.folder])
    env = make_server(sample, partial)
    # 実行
    result = env.call("describe", cwd=str(sample.folder), source="partial", kind="specs")
    # 検証
    assert result.is_error
    assert "KindNotServedError" in result.text
    assert "specs" in result.text
    assert "documents[1].schema" in result.text


def _outside_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """要求のログのうち作業範囲の外を読んだ記録を返す。"""
    return [record.getMessage() for record in caplog.records if OUTSIDE_LOG in record.getMessage()]


def test_normal_when_outside_scope(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """outside_scope: true で、scope に当たらない配信元の説明書を作業範囲の外として返す（正常系）。"""
    # 準備
    config = sample_config_text("instructions: |-\n  " + INSTRUCTIONS + "\n", name="other")
    sample = make_source("sample")
    other = make_source("other", sample_file_set(**{"project-index.yaml": config}))
    env = make_server(sample, other)
    cwd = str(sample.folder)
    caplog.set_level(logging.INFO)
    # 実行
    result = env.call("describe", cwd=cwd, source="other", outside_scope=True)
    as_json = env.call("describe", cwd=cwd, source="other", outside_scope=True, format="json")
    logged = _outside_logs(caplog)
    caplog.clear()
    inside = env.call("describe", cwd=cwd, source="sample", outside_scope=True, format="json")
    inside_logs = _outside_logs(caplog)
    listed = env.call("describe", cwd=cwd)
    # 検証
    lines = result.text.splitlines()
    assert not result.is_error
    assert lines[0] == OUTSIDE_LINE
    assert INSTRUCTIONS in result.text
    assert "| sample |" in result.text
    assert as_json.data["outside_scope"] is True
    assert any(cwd in message and "other" in message for message in logged)
    assert not inside.data.get("outside_scope")
    assert inside_logs == []
    assert "| other |" not in listed.text


def test_error_when_outside_read_disabled(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """outside_read: false の配信元は outside_scope: true でも断る（異常系）。"""
    # 準備
    sample = make_source("sample")
    closed = make_source("other", outside_read=False)
    opened = make_source("open")
    env = make_server(sample, closed, opened)
    cwd = str(sample.folder)
    caplog.set_level(logging.INFO)
    # 実行
    refused = env.call("describe", cwd=cwd, source="other", outside_scope=True)
    guided = env.call("describe", cwd=cwd, source="open")
    # 検証
    assert refused.is_error
    assert "SourceNotReadableError" in refused.text
    assert "other" in refused.text
    assert OUTSIDE_HINT not in refused.text
    assert _outside_logs(caplog) == []
    assert guided.is_error
    assert OUTSIDE_HINT in guided.text


def test_normal_when_outside_list(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    make_builtin_clone: Callable[[], Path],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """source を省いた outside_scope: true で、作業範囲の外で参照できる配信元の一覧を添える（正常系）。"""
    # 準備
    config = sample_config_text(
        _when_line(*OTHER_WHEN), name="other", description=OTHER_DESCRIPTION
    )
    sample = make_source("sample")
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    other = make_source("other", sample_file_set(**{"project-index.yaml": config}))
    closed = make_source("closed", outside_read=False)
    make_builtin_clone()
    env = make_server(sample, notes, other, closed)
    cwd = str(sample.folder)
    caplog.set_level(logging.INFO)
    # 実行
    result = env.call("describe", cwd=cwd, outside_scope=True)
    as_json = env.call("describe", cwd=cwd, outside_scope=True, format="json")
    plain_json = env.call("describe", cwd=cwd, format="json")
    logged = _outside_logs(caplog)
    listed = env.call("describe", cwd=cwd)
    # 検証
    assert not result.is_error
    head, outside = result.text.split(OUTSIDE_LINE)
    assert "| sample | write（作業中） |" in head
    assert "| notes | read |" in head
    assert f"| other | {OTHER_DESCRIPTION} | {'<br>'.join(OTHER_WHEN)} |" in outside
    assert "| sample |" not in outside
    assert "| notes |" not in outside
    assert "| closed |" not in outside
    assert "| project-index |" in outside
    assert [dig(row, "id") for row in as_yaml_list(dig(as_json.data, "outside_sources"))] == [
        "other",
        "project-index",
    ]
    assert dig(as_json.data, "outside_sources", 0) == {
        "id": "other",
        "description": OTHER_DESCRIPTION,
        "when": list(OTHER_WHEN),
    }
    assert as_json.data["sources"] == plain_json.data["sources"]
    assert "project-index" not in [
        dig(row, "source_id") for row in as_yaml_list(dig(plain_json.data, "sources"))
    ]
    assert logged == []
    assert OUTSIDE_LINE not in listed.text


def _sample_when(env: ServerEnv, cwd: str, **arguments: object) -> list[str] | None:
    """引数なしの一覧（`outside_scope` は引数のまま）の sample の `when` を返す。"""
    data = env.call("describe", cwd=cwd, format="json", **arguments).data
    rows = [*objects(dig(data, "sources")), *objects(data.get("outside_sources", []))]
    # `when` は文字列の並びか null
    return cast(
        "list[str] | None",
        next(row.get("when") for row in rows if row.get("id", row.get("source_id")) == "sample"),
    )


def test_normal_when_source_when_changed(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    commit_all: Callable[..., str],
    sample_file_set: Callable[..., dict[str, str]],
    sample_config_text: Callable[..., str],
) -> None:
    """default_ref に when の書き換えを commit した後の一覧が、裏の確認の後に書き換えた when を返す（正常系）。

    待たずに応答することと確認の重複の抑止は、単体テスト `test_describe_when_refresh_requested`・
    `test_source_registry_refresh_later_when_running` が確かめる。
    """
    # 準備
    config = sample_config_text(_when_line("前の使う場面"))
    sample = make_source("sample", sample_file_set(**{"project-index.yaml": config}))
    other = make_source("other")
    env = make_server(sample, other)
    cwd = str(sample.folder)
    other_cwd = str(other.folder)
    before = _sample_when(env, cwd)
    commit_all(
        sample.folder, {"project-index.yaml": sample_config_text(_when_line("後の使う場面"))}
    )
    # 実行
    first = _sample_when(env, cwd)
    deadline = time.monotonic() + REFRESH_WAIT_SEC
    after = first
    while after != ["後の使う場面"] and time.monotonic() < deadline:
        time.sleep(REFRESH_POLL_SEC)
        after = _sample_when(env, cwd)
    outside = _sample_when(env, other_cwd, outside_scope=True)
    # 検証
    assert before == ["前の使う場面"]
    assert after == ["後の使う場面"]
    assert outside == ["後の使う場面"]


def test_normal_when_refs_and_worktrees(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    add_worktree: Callable[..., Path],
) -> None:
    """source で、ブランチ・タグとワークツリーの一覧を返す（正常系）。"""
    # 準備
    sample = make_source("sample")
    run_git(sample.folder, "tag", "v0.1.0")
    worktree = add_worktree(sample.folder, "x")
    outside = sample.folder.parent / "outside"
    run_git(sample.folder, "worktree", "add", "-b", "feat/y", str(outside))
    notes = make_source("notes", git=False, scope_read=[sample.folder])
    env = make_server(sample, notes)
    cwd = str(sample.folder)
    # 実行
    result = env.call("describe", cwd=cwd, source="sample", format="json")
    plain = env.call("describe", cwd=cwd, source="notes", format="json")
    # 検証
    worktrees = {
        dig(item, "path"): item.get("branch") for item in objects(dig(result.data, "worktrees"))
    }
    assert {"develop", "feat/x"} <= set(as_yaml_list(dig(result.data, "refs", "branches")))
    assert "v0.1.0" in contents(dig(result.data, "refs", "tags"))
    assert worktrees == {str(worktree): "feat/x"}
    assert "refs" not in plain.data
    assert "worktrees" not in plain.data


def test_normal_when_kind_from_other_source(
    make_source: Callable[..., SourceSpec],
    make_schemas_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    ref_config_text: Callable[..., str],
) -> None:
    """documents[].schema でほかの配信元を指す種類は、参照したリビジョンのスキーマを $ref を解いて返す（正常系）。"""
    # 準備
    schemas = make_schemas_source(
        {"schemas/common.schema.yaml": "$defs:\n  text:\n    type: string\n    extra: true\n"}
    )
    sample = make_source(
        "sample",
        {
            "project-index.yaml": ref_config_text(
                "sample",
                [{"source": "schemas", "path": "schemas/note.schema.yaml", "ref": "v1"}],
            ),
            "notes/a.yaml": "id: a\nname: A\n",
        },
        git=False,
    )
    env = make_server(sample, schemas)
    # 実行
    result = env.call(
        "describe", cwd=str(sample.folder), source="sample", kind="note", format="json"
    )
    # 検証
    assert not result.is_error
    assert dig(result.data, "schema", "properties", "body") == {"type": "string"}


def test_normal_when_disk_storage(
    make_source: Callable[..., SourceSpec],
    make_server: Callable[..., ServerEnv],
    add_worktree: Callable[..., Path],
) -> None:
    """disk の配信元はブランチ・タグ・ワークツリーを返さない（正常系）。"""
    # 準備
    company = make_source("company", storage="disk")
    worktree = add_worktree(company.folder, "x")
    env = make_server(company)
    cwd = str(company.folder)
    # 実行
    result = env.call("describe", cwd=cwd, source="company", format="json")
    in_worktree = env.call("describe", cwd=cwd, source="company", worktree=str(worktree))
    # 検証
    assert not result.is_error
    assert result.data["kinds"]
    assert "refs" not in result.data
    assert "worktrees" not in result.data
    assert in_worktree.is_error
    assert "company は disk の配信元のため worktree を指定できません" in in_worktree.text


def _wait_checked(env: ServerEnv) -> None:
    """管理の MCP の `status` が `checking: false` を返すまで待つ（上限を超えたら AssertionError）。"""
    deadline = time.monotonic() + RECHECK_WAIT_SEC
    while env.call_admin("status", format="json").data["checking"]:
        if time.monotonic() > deadline:
            message = "起動の後の裏の検査が上限の時間までに済まなかった"
            raise AssertionError(message)
        time.sleep(0.1)


def test_normal_when_direct_commit_workplace(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
) -> None:
    """直コミットを呼べる作業場所から説明を読む（正常系）。"""
    # 準備
    direct = make_direct_commit_source()
    env = make_server(direct.spec)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # 実行
    listed = env.call("describe", cwd=str(direct.local), format="json")
    guide = env.call("describe", cwd=str(direct.local), source="sample", format="json")
    guide_text = env.call("describe", cwd=str(direct.local), source="sample")
    refused = env.call("describe", cwd=str(elsewhere), source="sample")
    # 検証
    row = next(
        item for item in objects(dig(listed.data, "sources")) if dig(item, "source_id") == "sample"
    )
    assert dig(row, "access") == "commit"
    assert dig(row, "direct_commit_kinds") == ["note"]
    assert dig(guide.data, "direct_commit", "branch") == "develop"
    assert dig(guide.data, "direct_commit", "kinds") == ["note"]
    assert "| note |" in guide_text.text
    assert "直コミット:" in guide_text.text
    assert refused.is_error
    assert "SourceNotReadableError" in refused.text


MISSING_DB_ROW = (
    "  - id: missing_db\n"
    "    sqlite:\n"
    "      file: data/missing.db\n"
    "      table: notes\n"
    "      columns: [{name: id, description: ID}]\n"
)


def test_normal_when_sqlite_kind(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """SQLite の表を指す行の種類で、スキーマの代わりに列の説明を返却し、開けない行と上限を超えた行を警告する（正常系）。"""
    from tests.integration.server.conftest import sqlite_files, write_notes_db

    # 準備
    sample = make_source("sample", sqlite_files(MISSING_DB_ROW, limit=1))
    write_notes_db(sample.folder)
    env = make_server(sample)
    env.wait_background()
    cwd = str(sample.folder)
    # 実行
    kind = env.call("describe", cwd=cwd, source="sample", kind="notes_db")
    kind_json = env.call("describe", cwd=cwd, source="sample", kind="notes_db", format="json")
    guide = env.call("describe", cwd=cwd, source="sample", format="json")
    summary_text = env.call("describe", cwd=cwd)
    summary = env.call("describe", cwd=cwd, format="json")
    listed = env.call("describe", cwd=cwd, warnings="full", format="json")
    # 検証
    assert "| id | text | ID |" in kind.text
    assert "| tags | json | タグ |" in kind.text
    assert "write_docs・delete_docs と list_changes の対象外" in kind.text
    assert [dig(column, "name") for column in as_yaml_list(dig(kind_json.data, "columns"))] == [
        "id",
        "title",
        "summary",
        "tags",
        "aliases",
    ]
    assert {
        dig(item, "id"): item.get("sqlite", False) for item in objects(dig(guide.data, "kinds"))
    } == {
        "sample": False,
        "notes_db": True,
        "missing_db": True,
    }
    assert strings(summary.data["warnings"]) == ["sample: SQLite の行の警告 2"]
    assert summary.data["warnings_note"] == DETAIL_NOTE
    summary_lines = summary_text.text.splitlines()
    assert summary_lines[-1] == DETAIL_NOTE
    assert not [line for line in summary_lines if line.startswith("ほかの配信元")]
    assert "warnings_omitted_sources" not in summary.data
    warnings = strings(listed.data["warnings"])
    assert any(w.startswith("sample: missing_db: ") and "data/missing.db" in w for w in warnings)
    assert any(w.startswith("sample: notes_db: ") and "1 行" in w for w in warnings)


PLAIN_DB_ROW = (
    "  - id: plain_db\n"
    "    sqlite:\n"
    "      file: data/plain.db\n"
    "      table: notes\n"
    "      columns:\n"
    "        - {name: id, description: ID}\n"
    "        - {name: labels, type: json, description: ラベル}\n"
)


def test_normal_when_json_column_schema_declared(
    make_source: Callable[..., SourceSpec], make_server: Callable[..., ServerEnv]
) -> None:
    """JSON 列の構造を宣言した種類で、宣言した構造と、`search_docs` に指定できる列内のキーのパスと型を返却する（正常系）。"""
    from tests.integration.server.conftest import (
        JSON_COLUMNS,
        json_columns_row,
        json_notes_files,
        write_json_notes_db,
    )

    # 準備
    row = json_columns_row(
        "notes_db", JSON_COLUMNS["stats"], JSON_COLUMNS["actions"], JSON_COLUMNS["labels"]
    )
    source = make_source("sample", json_notes_files(row + PLAIN_DB_ROW))
    write_json_notes_db(source.folder)
    env = make_server(source)
    cwd = str(source.folder)
    # 実行
    markdown = env.call("describe", cwd=cwd, source="sample", kind="notes_db")
    result = env.call("describe", cwd=cwd, source="sample", kind="notes_db", format="json")
    plain = env.call("describe", cwd=cwd, source="sample", kind="plain_db")
    searched = env.call(
        "search_docs",
        cwd=cwd,
        filter={
            "or": [
                {"field": "stats.count", "op": "exists"},
                {"field": "stats.projects", "op": "exists"},
                {"field": "actions[].issue", "op": "exists"},
                {"field": "actions[].issue.number", "op": "exists"},
            ]
        },
        format="json",
    )
    # 検証
    columns = {str(column["name"]): column for column in objects(result.data["columns"])}
    assert columns["stats"]["json"] == {
        "schema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "projects": {"type": "array", "items": {"type": "string"}},
            },
        },
        "fields": [
            {"name": "stats.count", "type": "number"},
            {"name": "stats.projects", "type": "array"},
        ],
    }
    assert dig(columns["actions"], "json", "fields") == [
        {"name": "actions[].issue", "type": "object"},
        {"name": "actions[].issue.number", "type": "number"},
    ]
    assert "json" not in columns["labels"]
    assert "json" not in columns["id"]
    assert (
        "| labels | json | ラベル |\n"
        "\n"
        "JSON 列内のキー（search_docs の項目に指定できます）\n"
        "\n"
        "| 項目 | 型 |\n"
        "| --- | --- |\n"
        "| stats.count | number |\n"
        "| stats.projects | array |\n"
        "| actions[].issue | object |\n"
        "| actions[].issue.number | number |\n"
    ) in markdown.text
    assert not searched.is_error
    assert "| labels | json | ラベル |" in plain.text
    assert "JSON 列内のキー" not in plain.text
